from playwright.sync_api import sync_playwright

def run():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        # Navigate to Hapag-Lloyd tracking for TXGU6539092
        # Use the URL from CARRIERS["Hapag-Lloyd"] in tracking.py?
        # Actually, let's just use the direct URL or start at the track-by-container page
        url = "https://www.hapag-lloyd.com/en/online-business/track/track-by-container-solution.html?blContainerNumber=TXGU6539092"
        page.goto(url, wait_until="networkidle")
        
        # Wait for something to load or just wait a bit
        page.wait_for_timeout(5000)
        
        page.wait_for_timeout(10000)
        
        # Dump the body HTML length and some text
        body_html = page.evaluate("document.body.innerHTML")
        body_text = page.evaluate("document.body.innerText")
        print("Body HTML length:", len(body_html))
        
        with open("hapag_dump.html", "w", encoding="utf-8") as f:
            f.write(body_html)
        
        print("Wrote hapag_dump.html")
        
        # Also check if there's an iframe
        iframes = page.evaluate("""() => document.querySelectorAll('iframe').length""")
        print("Iframes found:", iframes)
        
        browser.close()

if __name__ == "__main__":
    run()
