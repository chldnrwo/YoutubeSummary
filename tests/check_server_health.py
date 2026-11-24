import urllib.request
import ssl

ctx = ssl.create_default_context()
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE

urls = [
    "https://insightpipeline.duckdns.org/",
    "https://insightpipeline.duckdns.org/_stcore/health"
]

for url in urls:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10, context=ctx) as resp:
            print(f"URL: {url} -> Status: {resp.status}, Reason: {resp.reason}")
            body = resp.read(200).decode('utf-8', errors='ignore')
            print(f"Response snippet: {body[:100]}...")
    except Exception as e:
        print(f"URL: {url} -> Error: {e}")
