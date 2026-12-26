#!/bin/bash
cd "$(dirname "$0")" || exit 1
if ! command -v python3 >/dev/null; then echo "Python is not installed. Get it from python.org, then open this file again."; read -r; exit 1; fi
if [ ! -f .venv/ready.txt ]; then
  echo "First start: installing. This takes a few minutes and needs internet."
  if python3 -m venv .venv && .venv/bin/python -m pip install -r requirements.txt; then echo ok > .venv/ready.txt
  else echo "Something went wrong while installing. Send a photo of this window for help."; read -r; exit 1; fi
fi
if [ ! -f .env ]; then
  echo "Paste your AI key (Groq or OpenAI) and press Enter. No key yet? Just press Enter."
  read -r -p "Key: " KEY
  if [ -n "$KEY" ]; then echo "LLM_API_KEY=$KEY" > .env; fi
fi
echo "Spotwise is opening in your browser. Keep this window open."
.venv/bin/python -m streamlit run app.py
