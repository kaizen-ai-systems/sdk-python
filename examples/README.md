# Python examples

## 1. Pick a starting point

Try the [GPU deal finder](gpu_deal_finder.py) with just a dashboard API key. The [coverage report](unanswered_to_glossary.py) and [embedded handler](embedded_multitenant_fastapi.py) work with your own data.

## 2. Install

Use Python 3.9 or newer. Run these commands from the repository root.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install kaizen-ai-sdk
```

Use `python -m pip install -e .` to try the checked-out SDK instead.

## 3. Set your key

```sh
export KAIZEN_API_KEY='your-dashboard-key'
```

Keep it on the server. For your own data, also export `KAIZEN_SOURCE_ID` from the dashboard. Hosted Kaizen needs an internet-reachable, read-only PostgreSQL or MySQL connection such as Neon, Supabase or RDS. It rejects `localhost` and `127.0.0.1`.

## 4. Run an example

```sh
python examples/gpu_deal_finder.py
```

With a connected source, run `python examples/quickstart.py` for [SQL only](quickstart.py) or `python examples/unanswered_to_glossary.py` to review blocked and unanswered questions.

## 5. Read the output

GPU prices are per instance per hour. Check freshness and the ranking reasons before comparing offers. The coverage report shows counts and reasons without printing prompts. Groups containing tenant questions have no sample text. For 403 or 404, check ownership and feature availability.

## 6. Take the next step

Edit the proposed column and label to match your source. Run `APPLY_GLOSSARY=true python examples/unanswered_to_glossary.py` to save the label. The example skips an existing rule. Check the report again after a week.

For embedded Kai, [set a PostgreSQL tenant policy](../README.md#tenant-scoping-postgresql-only-and-unanswered-questions). Call `ask_kai(tenant_id, prompt)` from your backend using the organization from a verified session. The function returns an HTTP status and a JSON-ready dictionary. Only `completed` with a verified `tenant_scope` receipt carries an answer. The optional FastAPI route is in the comments.
