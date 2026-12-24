from playwright.sync_api import sync_playwright

# Change this to your app's address
URL = "https://english-tracker-fab946rgkcy2nhxjgkbhux.streamlit.app/"

with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page()
    page.goto(URL, timeout=90_000)
    page.wait_for_timeout(15_000)  # let the page finish loading

    button = page.get_by_role("button", name="Yes, get this app back up!")
    if button.count():
        button.click()
        page.wait_for_timeout(90_000)  # give the app time to start
        print("App was asleep. Wake button clicked.")
    else:
        print("No wake button found.")

    browser.close()
