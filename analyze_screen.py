#!/usr/bin/env python3
"""Analyze what's currently visible on the screen"""
import os
import subprocess
os.environ['DISPLAY'] = ':0'
subprocess.run(["wtype", "-k", "Escape"], capture_output=True)
subprocess.run(["wtype", "-k", "Escape"], capture_output=True)
import time
time.sleep(0.3)
from PIL import ImageGrab
import pytesseract

# Capture screen
img = ImageGrab.grab()
print(f"Full screen size: {img.size}")

# Try to detect if we can find text patterns
# Crop different regions to find where the browser is
width, height = img.size
regions = [
    ("Full", img),
    ("Top Half", img.crop((0, 0, width, height * 0.5))),
    ("Bottom Half", img.crop((0, height * 0.5, width, height))),
    ("Left Half", img.crop((0, 0, width * 0.5, height))),
    ("Right Half", img.crop((width * 0.5, 0, width, height))),
]

for name, region in regions:
    text = pytesseract.image_to_string(region)
    # Count if it looks like a webpage (contains common web elements)
    score = 0
    indicators = ['salesforce', 'login', 'sign in', 'username', 'password', 'email', 'search', 'menu', 'user', 'company', 'services', 'crm', 'solutions', 'products', 'pricing', 'resources']
    text_lower = text.lower()
    for ind in indicators:
        if ind in text_lower:
            score += 1
    # Also check for common webpage layout
    lines = len([l for l in text.split('\n') if l.strip()])
    if lines > 5:
        score += 1

    print(f"\n{'='*50}")
    print(f"Region: {name} - Score: {score}")
    print(f"{'='*50}")
    if score > 0:
        print(text[:800])
