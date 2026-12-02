FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY restart_recovery.py bot.py config.py player_positions.py emoji_map.py budget_rules.py private_roster.py ./
COPY roster_prices.py ./
COPY owner_store.py ./
COPY draft_history.py player_draft_history.json ./
COPY tests/ ./tests/
RUN python -m unittest discover -s tests -v

CMD ["python", "bot.py"]
