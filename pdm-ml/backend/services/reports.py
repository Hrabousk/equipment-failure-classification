from datetime import datetime, timezone
from xml.sax.saxutils import escape as xml_escape
import io
import json
import os


from settings import APP_TZ, BASE_DIR


FAILURE_NAMES = {
    "UNKNOWN":"Тип не определён", "RNF":"Случайный отказ",
    "OK": "Норма",
    "TWF": "Износ режущего инструмента",
    "HDF": "Нарушение теплоотвода",
    "PWF": "Отказ по мощности привода",
    "OSF": "Механическая перегрузка",
    "SERVICE": "Регламентная замена инструмента",
    "LOAD": "Рост нагрузки привода",
    "HEAT": "Ухудшение охлаждения",
}
STATUS_RU = {"normalized":"нормализован","new": "новый", "confirmed": "подтверждён", "rejected": "отклонён", "closed": "закрыт",
             "in_progress": "в работе", "done": "выполнен", "cancelled": "отменён"}


def lt(dt: datetime) -> str:
    return dt.astimezone(APP_TZ).strftime("%d.%m.%Y %H:%M")


class ReportGenerator:
    _font_ready = False

    @classmethod
    def _fonts(cls):
        if not cls._font_ready:
            from reportlab.pdfbase import pdfmetrics
            from reportlab.pdfbase.ttfonts import TTFont
            pdfmetrics.registerFont(TTFont("DejaVu", os.path.join(BASE_DIR, "fonts", "DejaVuSans.ttf")))
            pdfmetrics.registerFont(TTFont("DejaVu-Bold", os.path.join(BASE_DIR, "fonts", "DejaVuSans-Bold.ttf")))
            cls._font_ready = True

    @classmethod
    def defect_act_pdf(cls, inc, eq, snap, reviewer) -> bytes:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle
        from reportlab.lib.units import mm
        from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

        cls._fonts()
        buf = io.BytesIO()
        doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=20 * mm, rightMargin=15 * mm,
                                topMargin=15 * mm, bottomMargin=15 * mm)
        h = ParagraphStyle("h", fontName="DejaVu-Bold", fontSize=14, leading=18, alignment=1, spaceAfter=4)
        n = ParagraphStyle("n", fontName="DejaVu", fontSize=10.5, leading=14)
        el = [Paragraph(f"АКТ ДЕФЕКТАЦИИ № {inc['id']}", h),
              Paragraph(f"от {lt(inc['detected_at'])}", ParagraphStyle("c", parent=n, alignment=1)),
              Spacer(1, 8 * mm)]
        cell = ParagraphStyle("cell", parent=n, fontSize=10, leading=12)
        data = [
            ["Оборудование", f"{eq['name']} (инв. № {eq['id']}, класс {eq['machine_type']})"],
            ["Расположение", eq["description"] or "—"],
            ["Тип дефекта", f"{inc['failure_type']} — {FAILURE_NAMES.get(inc['failure_type'], '')}"],
            ["Уровень события", 'Предупреждение модели' if inc.get('severity') == 'warning' else 'Критическое событие'],
            ["Макс. оценка ML", f"{inc['risk'] * 100:.1f} %"],
            ["Источник диагностики", inc['diagnostic_source']],
            ["Статус инцидента", STATUS_RU.get(inc["status"], inc["status"])],
            ["Проверил", reviewer or "—"],
        ]
        details = inc.get('diagnostic_details') or {}
        if isinstance(details, str):
            details = json.loads(details)
        if 'threshold' in details:
            data.append(['Порог тревоги', f"{details['threshold']:.2%}"])
        if details.get('missed'):
            data.append(['Предупреждение', 'До остановки не сформировано'])
        if inc.get('critical_at'):
            data.append(['Аварийная остановка', lt(inc['critical_at'])])
        label = ParagraphStyle("label", parent=cell, fontName="DejaVu-Bold")
        tbl_style = TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                                ("BACKGROUND", (0, 0), (0, -1), colors.whitesmoke)])
        def act_table(rows, widths, headers=0):
            cells = [[Paragraph(xml_escape(str(key)), label), Paragraph(xml_escape(str(value)), cell)]
                     for key, value in rows]
            return Table(cells, colWidths=widths, style=tbl_style, repeatRows=headers, splitInRow=1)

        el.append(act_table(data, ["37%", "63%"]))
        el.append(Paragraph("Показания датчиков на момент фиксации:",
                            ParagraphStyle("b", parent=n, fontName="DejaVu-Bold", keepWithNext=True,
                                           spaceBefore=6 * mm, spaceAfter=2 * mm)))
        if snap:
            sdata = [["Параметр", "Значение"],
                     ["Температура воздуха, K", f"{snap['air_temp']:.1f}"],
                     ["Температура процесса, K", f"{snap['process_temp']:.1f}"],
                     ["Частота вращения шпинделя, об/мин", f"{snap['rpm']:.0f}"],
                     ["Крутящий момент, Н·м", f"{snap['torque']:.1f}"],
                     ["Износ резца, мин", f"{snap['tool_wear']:.0f}"]]
            el.append(act_table(sdata, ["65%", "35%"], headers=1))
        else:
            el.append(Paragraph("нет данных телеметрии", n))
        el.append(KeepTogether([Spacer(1, 6 * mm),
               Paragraph("Заключение: событие зарегистрировано системой диагностики. "
                         "Оценка модели относится к текущему замеру. Остановка задаётся сценарием стенда. "
                         "Необходимость и состав обслуживания определяет инженер.", n),
               Spacer(1, 18 * mm),
               Paragraph("Инженер ТОиР ____________________ / ____________________", n),
               Spacer(1, 8 * mm),
               Paragraph("Мастер участка ____________________ / ____________________", n)]))
        doc.build(el)
        return buf.getvalue()

    @staticmethod
    def runtime_xlsx(data) -> bytes:
        from openpyxl.workbook.workbook import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill

        wb = Workbook()
        ws = wb.active
        ws.title = "Наработка"
        ws.append(["Сводная ведомость наработки оборудования"])
        ws["A1"].font = Font(bold=True, size=14)
        ws.append([f"Сформировано: {lt(datetime.now(timezone.utc))}"])
        ws.append([])
        head = ["ID", "Оборудование", "Класс", "Статус", "Наблюдаемая работа, ч", "Ср. t процесса, K",
                "Ср. обороты", "Макс. износ, мин", "Инцидентов", "Подтверждено", "Набл. ч / подтв. событие"]
        ws.append(head)
        for cell in ws[4]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="1F4E78")
            cell.alignment = Alignment(horizontal="center", wrap_text=True)
        for r in data:
            ws.append([r["id"], r["name"], r["machine_type"], {"ok": "норма", "warning": "предупреждение", "alarm": "тревога", "maintenance": "на ТО"}[r["status"]], float(r["hours"] or 0),
                       r["avg_proc"], r["avg_rpm"], r["max_wear"], r["incidents"], r["confirmed"],
                       float(r["mtbf"]) if r["mtbf"] is not None else None])
        for col, w in zip("ABCDEFGHIJK", [6, 40, 7, 13, 13, 15, 12, 15, 12, 14, 18]):
            ws.column_dimensions[col].width = w
        for row in ws.iter_rows(min_row=5, min_col=5, max_col=11):
            for c in row:
                c.number_format = "0.00"
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()

    @staticmethod
    def work_permit_docx(o) -> bytes:
        from docx import Document
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.shared import Pt

        d = Document()
        d.styles["Normal"].font.name = "Times New Roman"
        d.styles["Normal"].font.size = Pt(12)
        t = d.add_paragraph()
        t.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r = t.add_run(f"НАРЯД-ДОПУСК № {o['number']}\nна проведение ремонтных работ")
        r.bold = True
        r.font.size = Pt(14)
        d.add_paragraph(f"Дата выдачи: {lt(o['created_at'])}")
        d.add_paragraph(f"Оборудование: {o.get('equipment_name') or 'не указано (плановая закупка)'}")
        if o.get("failure_type"):
            d.add_paragraph(f"Основание: инцидент № {o['incident_id']} — "
                            f"{FAILURE_NAMES.get(o['failure_type'], o['failure_type'])} "
                            f"(макс. оценка ML {o['risk'] * 100:.1f} %)")
        d.add_paragraph(f"Ответственный исполнитель: {o['author']}")
        d.add_paragraph(f"Статус наряда: {STATUS_RU.get(o['status'], o['status'])}")
        d.add_paragraph("Комплектующие, выданные со склада:").runs[0].bold = True
        tbl = d.add_table(rows=1, cols=5)
        tbl.style = "Table Grid"
        for i, h in enumerate(["Артикул", "Наименование", "Кол-во", "Цена, BYN", "Сумма, BYN"]):
            tbl.rows[0].cells[i].text = h
        for it in o["items"]:
            c = tbl.add_row().cells
            c[0].text, c[1].text, c[2].text = it["sku"], it["name"], str(it["qty"])
            c[3].text = f"{it['price_fixed']:.2f}"
            c[4].text = f"{it['price_fixed'] * it['qty']:.2f}"
        d.add_paragraph()
        d.add_paragraph(f"Скидка: {o['discount_pct']:.0f} %   Итого: {o['total_byn']:.2f} BYN"
                        + ("" if o["currency"] == "BYN" else
                           f"  ({o['total']:.2f} {o['currency']} по курсу {o['rate_to_byn']:.4f})"))
        d.add_paragraph("Меры безопасности:").runs[0].bold = True
        for m in ["Отключить станок от сети питания, вывесить плакат «Не включать! Работают люди».",
                  "Убедиться в полной остановке шпинделя и отсутствии остаточного давления.",
                  "Работы выполнять в спецодежде и защитных очках.",
                  "После ремонта выполнить пробный пуск на холостом ходу."]:
            d.add_paragraph(m, style="List Number")
        d.add_paragraph("\nНаряд выдал ____________________     Наряд принял ____________________")
        buf = io.BytesIO()
        d.save(buf)
        return buf.getvalue()
