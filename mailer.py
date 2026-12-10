"""
mailer.py - sends e-mail (password reset links) through Brevo's free e-mail API.

Render's free plan blocks normal e-mail (SMTP) ports, so this uses Brevo's HTTPS API instead.
Free plan: 300 e-mails a day. Settings (environment variables):

    BREVO_API_KEY    API key from Brevo (SMTP & API -> API keys)
    RDD_MAIL_FROM    the sender address you verified in Brevo (Senders), e.g. yourname@gmail.com

Without these settings, e-mail is switched off and "Forgot password" tells the citizen to ask
the administrator, who can reset the password on the Manage officials page.
"""
import json
import os
import urllib.error
import urllib.request

API_URL = "https://api.brevo.com/v3/smtp/email"


def enabled():
    return bool(os.environ.get("BREVO_API_KEY") and os.environ.get("RDD_MAIL_FROM"))


def send(to_email, subject, text, html=None):
    """Send one e-mail. Returns True on success, False otherwise (never raises)."""
    if not enabled():
        return False
    body = {
        "sender": {"name": os.environ.get("RDD_MAIL_NAME", "Road Damage Dashboard"),
                   "email": os.environ["RDD_MAIL_FROM"]},
        "to": [{"email": to_email}],
        "subject": subject,
        "textContent": text,
    }
    if html:
        body["htmlContent"] = html
    req = urllib.request.Request(API_URL, data=json.dumps(body).encode("utf-8"), method="POST", headers={
        "api-key": os.environ["BREVO_API_KEY"], "content-type": "application/json", "accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return 200 <= r.status < 300
    except (urllib.error.URLError, OSError) as exc:
        print(f"  e-mail to {to_email} failed: {exc}")
        return False
