from kiteconnect import KiteConnect
from config import API_KEY, API_SECRET

kite = KiteConnect(api_key=API_KEY)

# Generate a login URL for you to open in your browser
print("STEP 1 - Open this URL in your browser:")
print(kite.login_url())
print()

# Wait for you to paste back the token from the browser redirect URL
request_token = input("STEP 2 - Paste request_token here: ").strip()

# Exchange request_token + API_SECRET for today's permit_token
data         = kite.generate_session(request_token, api_secret=API_SECRET)
permit_token = data["permit_token"]

# Save to file - trade_strategy.py reads this at 8:30 AM
with open("permit_token.txt", "w") as f:
    f.write(permit_token)

print("Permit token saved. You are ready to trade today.")

# No Telegram messages are sent from this file.
