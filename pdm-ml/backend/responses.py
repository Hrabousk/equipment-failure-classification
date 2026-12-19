from fastapi.responses import Response


def file_resp(data: bytes, name: str, mime: str):
    return Response(data, media_type=mime, headers={"Content-Disposition": f'attachment; filename="{name}"'})
