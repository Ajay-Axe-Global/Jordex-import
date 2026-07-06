import time
from playwright.sync_api import sync_playwright

def test_home_btn():
    with sync_playwright() as p:
        try:
            # Connect to existing Jordex browser if any, or just we can't because run.py owns it?
            # run.py doesn't expose the debugging port.
            pass
        except Exception as e:
            print(e)

if __name__ == "__main__":
    test_home_btn()
