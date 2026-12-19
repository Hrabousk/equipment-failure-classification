from datetime import datetime, timezone
import csv
import io
import json
import xml.etree.ElementTree as ET


class DataExchangeManager:
    @staticmethod
    def parse(upload_name: str, raw: bytes) -> list[dict]:
        text = raw.decode("utf-8-sig")
        if upload_name.lower().endswith(".json"):
            data = json.loads(text)
            if isinstance(data, dict):
                data = next(iter(data.values()))
            return list(data)
        return list(csv.DictReader(io.StringIO(text), delimiter=";" if ";" in text.splitlines()[0] else ","))

    @staticmethod
    def to_xml(root_name: str, item_name: str, items: list[dict]) -> bytes:
        root = ET.Element(root_name, exported_at=datetime.now(timezone.utc).isoformat())
        for it in items:
            el = ET.SubElement(root, item_name)
            for k, v in it.items():
                ET.SubElement(el, k).text = "" if v is None else str(v)
        ET.indent(root)
        return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def jsonable(items):
    return json.loads(json.dumps(items, default=str, ensure_ascii=False))
