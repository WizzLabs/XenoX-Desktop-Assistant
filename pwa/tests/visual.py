from pathlib import Path

def capture(page, name):
    directory = Path("build/screens")
    directory.mkdir(exist_ok=True,parents=True)
    for w,h in [(360,800),(390,844),(412,915),(768,1024),(844,390)]:
        page.set_viewport_size({"width":w,"height":h})
        page.wait_for_timeout(310)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.screenshot(path=str(directory/f"mobile-{name}-{w}.png"))
    page.set_viewport_size({"width":360,"height":740})

