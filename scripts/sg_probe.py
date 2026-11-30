import urllib.request, pathlib
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
out = pathlib.Path("debug"); out.mkdir(exist_ok=True)
try:
    r = urllib.request.urlopen(urllib.request.Request("https://statusgator.com/services/microsoft-365-suite", headers={"User-Agent": UA}), timeout=30)
    (out / "m365-suite.html").write_text(r.read().decode("utf-8", "replace")); print("ok", r.status)
except Exception as e:
    (out / "m365-suite.err").write_text(repr(e)); print("ERR", e)
