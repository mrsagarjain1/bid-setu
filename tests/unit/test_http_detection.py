"""Unit tests for fail-closed CAPTCHA and maintenance page detection."""

from pnc_bidding.scraper.http import detect_portal_block


def test_detects_nic_maintenance_page():
    html = "<html><head><title>Portal Maintenance</title></head><body>Portal Under Maintenance</body></html>"
    block = detect_portal_block("https://pmgsytenders.gov.in/Announcement.html", 200, html)
    assert block is not None
    assert block[0] == "maintenance"


def test_detects_cloudflare_verification_403():
    html = "<html><head><title>Just a moment...</title></head><body>Performing security verification</body></html>"
    block = detect_portal_block("https://example.gov.in/tenders", 403, html)
    assert block is not None
    assert block[0] == "captcha"


def test_detects_gepnic_image_captcha_form():
    html = (
        '<html><body><form><img id="captchaImage"/><input id="captchaText"/></form></body></html>'
    )
    block = detect_portal_block("https://etenders.gov.in/eprocure/app", 200, html)
    assert block is not None
    assert block[0] == "captcha"


def test_allows_normal_tender_html():
    html = "<html><head><title>Current Tenders</title></head><body><table><tr><td>NH-913</td></tr></table></body></html>"
    assert detect_portal_block("https://nhidcl.com/en/tender", 200, html) is None
