from email.message import EmailMessage
import http.client
import json
import os
import smtplib
import ssl

import gmail_mail


def send_email_code(email, purpose, code):
    message = EmailMessage()
    message["From"] = os.environ["SMTP_FROM"]
    message["To"] = email
    message["Subject"] = "PdM · " + ("Регистрация" if purpose == "register" else "Восстановление пароля")
    message.set_content(f"Ваш код: {code}. Он действует 10 минут. Если вы не запрашивали код, проигнорируйте письмо.")
    if gmail_mail.TOKEN.is_file():
        gmail_mail.send(message)
        return
    api_key = os.getenv("BREVO_API_KEY")
    if api_key:
        payload = {"sender": {"email": str(message["From"])}, "to": [{"email": email}],
                   "subject": str(message["Subject"]), "textContent": message.get_content()}
        connection = http.client.HTTPSConnection("api.brevo.com", timeout=15)
        try:
            connection.request("POST", "/v3/smtp/email", json.dumps(payload).encode(),
                               {"api-key": api_key, "Content-Type": "application/json"})
            response = connection.getresponse()
            if response.status != 201:
                raise RuntimeError(f"Brevo HTTP {response.status}")
        finally:
            connection.close()
        return
    host = os.environ["SMTP_HOST"]
    mode = os.getenv("SMTP_SECURITY", "starttls")
    port = int(os.getenv("SMTP_PORT", "465" if mode == "ssl" else "587"))
    if mode == "plain" and host not in ("mail", "localhost", "127.0.0.1"):
        raise ValueError("Для внешней почты требуется TLS")
    if mode not in ("ssl", "starttls", "plain"):
        raise ValueError("SMTP_SECURITY")
    options = {"context": ssl.create_default_context()} if mode == "ssl" else {}
    client = smtplib.SMTP_SSL if mode == "ssl" else smtplib.SMTP
    smtp = client(host, port, timeout=12, **options)
    try:
        if mode == "starttls":
            smtp.starttls(context=ssl.create_default_context())
        if os.getenv("SMTP_USER"):
            smtp.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
        smtp.send_message(message)
        # DATA was accepted. A failure during QUIT must not invalidate the emailed code.
        try:
            smtp.quit()
        except OSError:
            pass
    finally:
        smtp.close()
