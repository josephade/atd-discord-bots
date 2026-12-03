FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY clock_card.py bot.py config.py draft.py adp.py theme_clock.py admin_routing.py ./
COPY stallers.py ./
COPY tests/ ./tests/
RUN python -m unittest discover -s tests -p test_anonymous_clock.py -v
RUN python -m unittest discover -s tests -p test_timer_pause.py -v
RUN python -m unittest discover -s tests -p test_budget_prices.py -v
RUN python -m unittest discover -s tests -p test_paused_challenges.py -v
RUN python -m unittest discover -s tests -p test_silent_recovery.py -v
RUN python -m unittest discover -s tests -p test_mobile_pick_format.py -v
RUN python -m unittest discover -s tests -p test_clock_identity.py -v
RUN python -m unittest discover -s tests -p test_draftstaller.py -v
RUN python -m unittest discover -s tests -p test_round_list_metadata.py -v
RUN python -m unittest discover -s tests -p test_short_clock_challenge.py -v

# Draft state persisted to a Fly volume mounted at /data
ENV STATE_DIR=/data

CMD ["python", "bot.py"]
