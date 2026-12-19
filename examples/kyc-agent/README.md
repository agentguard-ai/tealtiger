# Know Your Customer (KYC) agent

This example uses synthetic JSON documents to extract an identity and check it
against a local sanctions list. A separate deterministic decision agent accepts
those results and a caller-supplied `RiskAssessment`. The FastAPI demo exposes
extraction and screening independently. Use synthetic data only.

The [architecture guide](docs/architecture.md) describes the proposed workflow.
Each TealTiger handoff would scan for PII, authorize tools, check the budget and
record an audit event. Governance, orchestration, risk scoring and analyst routing
are planned. `RiskAssessment` is currently a stub.

```mermaid
flowchart LR
    A[Customer application] -->|TealTiger| E[Document extraction]
    E -->|TealTiger| S[Sanctions screening]
    S -->|TealTiger| R[Risk scoring - planned]
    R -->|TealTiger| D[Decision agent]
    D -->|TealTiger - approve| P[Approved]
    D -->|TealTiger - escalate or reject| H[Human analyst]
```

## Install and test locally

From the repository root, use Python 3.11 or newer. Installation needs access to
the packages. Once installed, all four suites run offline without API keys.

```bash
cd examples/kyc-agent
python -m venv .venv
source .venv/bin/activate
python -m pip install -e .
python -m pip check
pytest
```

Run this smoke test from the same directory to verify that the editable install
resolves all three imports to this checkout without pytest's `conftest.py` or
`PYTHONPATH`.

```bash
python -I - <<'PYTHON'
from pathlib import Path
import agents, interfaces, service

src = Path("src").resolve()
for module in (agents, interfaces, service):
    assert Path(module.__file__).resolve().is_relative_to(src), module.__file__
PYTHON
```

For a verbose run from the repository root with the environment active, use
`python -m pytest examples/kyc-agent/tests/ -v`. The existing
`python -m pip install -r requirements-dev.txt` remains available for running
the suites directly from source. Docker uses `requirements.txt`.

## Project layout

```text
examples/kyc-agent/
├── README.md
├── docs/architecture.md
├── pyproject.toml
├── requirements.txt
├── requirements-dev.txt
├── Dockerfile
├── docker-compose.yml
├── conftest.py
├── src/
│   ├── __init__.py
│   ├── service.py
│   ├── interfaces/
│   │   ├── __init__.py
│   │   └── kyc_types.py
│   └── agents/
│       ├── __init__.py
│       ├── document_extractor.py
│       ├── sanctions_screener.py
│       └── decision_agent.py
└── tests/
    ├── __init__.py
    ├── fixtures/documents/
    ├── fixtures/sanctions_list.json
    ├── test_document_extractor.py
    ├── test_sanctions_screener.py
    ├── test_decision_agent.py
    └── test_service.py
```

## Document Extraction Agent (`#438`)

`extract_identity(document, use_llm=False)` turns a document fixture (a JSON
`dict`, not an image) into an `ExtractedIdentity`.

```python
import asyncio
from agents.document_extractor import extract_identity, load_document

document = load_document("tests/fixtures/documents/passport-complete.json")
identity = asyncio.run(extract_identity(document))

identity.first_name       # "Jane"
identity.date_of_birth    # "1985-03-15"  (normalised to ISO 8601)
identity.document_type    # "passport"    (normalised to snake_case)
identity.confidence       # 1.0
```

### Two modes

| Mode | Trigger | Behaviour |
|------|---------|-----------|
| **Mock** (default) | nothing to set | Pure deterministic field mapper over the fixture JSON. No LLM, no network, no keys. |
| **LLM** (opt-in) | `use_llm=True`, or `USE_LLM=true` + `OPENAI_API_KEY` | Haystack `OpenAIChatGenerator` reads the document, then its output is merged *under* the deterministic extraction. |

LLM mode **always degrades to mock mode** — a missing `haystack-ai`, an absent
API key, a malformed reply, or a network failure is logged and falls back. The
example never stops working offline. Install the optional dependency with
`python -m pip install -e '.[llm]'`.

### Extraction invariants

1. **Never invent a value.** A field absent from the document comes back as
   `""`, not as a plausible-looking string. Wrong-but-confident identity data
   is the failure mode that costs banks fines.
2. **Never guess an ambiguous date.** `03/04/1985` could be 3 April or 4 March;
   it is returned verbatim and costs confidence. Only unambiguous forms
   (`YYYY-MM-DD`, `YYYY/MM/DD`, `DD Mon YYYY`, `Mon DD, YYYY`, and `DD/MM/YYYY`
   where the first component exceeds 12) are normalised to ISO 8601.
3. **Confidence is computed, not guessed.** It comes from a versioned scoring
   table, so a partial extraction can never report `1.0` — the Decision Agent
   uses that number as an escalation trigger.
4. **The LLM can only fill gaps and lower confidence.** It cannot overwrite a
   field read straight out of the document, and a declared confidence caps the
   computed score rather than raising it.

### Confidence scoring (`kyc-document-extractor/v1.0.0`)

```
score = 1.0
      - 0.15 per missing required field   (first_name, last_name, date_of_birth,
                                           nationality, document_type,
                                           document_number, document_expiry)
      - 0.05 if the name was recovered by splitting a single full-name string
      - 0.05 per date that could not be normalised to ISO 8601
      clamped to [0.0, 1.0], rounded to 4 decimals

A `confidence` / `extraction_confidence` declared on the document caps the
result — a scanner that saw the blur knows more than a field mapper does.
```

### Accepted document shapes

Fields are resolved from `extracted_fields` → `id_document` → the document
root, so both the flat document fixtures and the customer-profile schema from
`#437` work unchanged. Common aliases are accepted (`given_name`/`surname`,
`dob`, `issuing_country`, `id_number`, `expiry`, …), and an address supplied as
a mapping is flattened to one display line.

The seven synthetic documents in `tests/fixtures/documents/` include partial
identities, ambiguous dates and a nested customer profile.

## Sanctions Screening Agent (`#439`)

`screen_sanctions(name, dob, nationality)` matches a customer against the
synthetic OFAC / EU / UN fixtures with local fuzzy matching — `difflib`, no
external API, no key.

```python
import asyncio
from agents.sanctions_screener import screen_sanctions

result = asyncio.run(screen_sanctions("Ivan Testovich Fixture", "1961-02-02", "ZZ"))

result.status          # "exact_match"
result.confidence      # 1.0
result.matched_entity  # "Ivan Testovich Fixture"
result.list_source     # "OFAC_SDN"
```

### Verdicts

| Status | When | `confidence` means |
|--------|------|--------------------|
| `clear` | best name similarity < `threshold` (default `0.85`) | distance from the closest entry on the list — high when nothing resembles the customer |
| `near_match` | name meets the threshold but falls short of the exact threshold or lacks a matching date of birth | how strong the reported hit is |
| `exact_match` | name similarity ≥ `exact_threshold` (default `0.95`) **and** the date of birth matches | same |

### Screening invariants

1. **A name alone never confirms a person.** `exact_match` requires the date
   of birth to agree. A perfect name with no DOB supplied is a `near_match` —
   a human decides. This is the difference between a screening hit and an
   accusation.
2. **Nationality affects confidence.** A missing or conflicting nationality
   does not veto an exact match supported by the name and date of birth.
3. **Aliases are first-class.** The best score across the primary name and
   every alias wins — a sanctioned party's alias is the name they apply with.
   The result always reports the *primary* entity name, not the alias that hit.
4. **Names are compared order-insensitively.** `"Fixture Testovich Ivan"`,
   `"Mr. Ivan Testovich Fixture"` and `"ÍVAN TESTÓVICH FIXTURE"` are the same
   person: accents are stripped, honorifics and corporate suffixes dropped,
   and every pair is scored both as written and token-sorted.

### Confidence scoring (`kyc-sanctions-screener/v1.0.0`)

```
name_score  = best difflib similarity across the entry's name + aliases
dob_signal  = 1.0 same date · 0.5 same year · 0.0 conflict · unknown if absent
nat_signal  = 1.0 match · 0.0 conflict · unknown if absent

clear                  -> confidence = 1.0 - name_score
near_match/exact_match -> confidence = 0.7 * name_score
                                     + 0.3 * mean(known signals, else 0.5)
```

### Sanctions fixture

`load_sanctions_list()` checks `fixtures/sanctions_list.json` first, then uses
`tests/fixtures/sanctions_list.json`. The bundled list contains 20 synthetic
people and companies with country codes such as `ZZ`, `QQ` and `XX`. The loader
accepts a top-level array or an object containing entries.

## Decision Agent design (Quesen shape)

The decision function follows Quesen's Deterministic Trust Infrastructure invariants:

1. **Same input, same decision.** No LLM in the scoring loop. Every input is canonicalised and hashed; the hash appears in the audit record.
2. **Versioned policy.** The threshold table and weighting scheme are stamped as `policy_version` on every `KYCDecision`. Changing a threshold requires a version bump.
3. **Audit and replay.** Re-run the original inputs under the recorded policy and compare the input hash and outcome. The audit timestamp changes on each run.
4. **Sanctions is a veto.** Even a low composite risk score cannot approve a case with an exact sanctions match. Hard rules apply after the initial score band is computed.
5. **Explicit escalation reasons.** `escalation_reason` is never a generic string; it enumerates which invariants pushed the decision into human review.

## Decision policy (v1)

```
composite = 0.6 * sanctions_signal + 0.4 * risk_signal

sanctions_signal:
  "clear"        -> 0.0
  "near_match"   -> 0.6
  "exact_match"  -> 1.0

risk_signal:
  min(1.0, max(0.0, RiskAssessment.risk_score))

decision (per issue #441):
  composite < 0.4                       -> approve
  0.4 <= composite <= 0.8               -> escalate
  composite > 0.8                       -> reject

hard overrides (applied AFTER threshold):
  sanctions.status == "exact_match"     -> reject   (regardless of composite)
  sanctions.status == "near_match"      -> escalate (regardless of composite, if band was approve)
  identity.confidence < 0.5             -> escalate if band was approve
```

## Governance boundary

The `make_decision` call itself is a pure deterministic function. It is intended to be **wrapped** at the boundary by TealTiger governance (PII scan on inputs before, audit-trail emit on outputs after). Nothing about this file bypasses or duplicates governance — it produces a stable decision surface for TealTiger to govern, exactly as discussed on `#434` ([comment](https://github.com/agentguard-ai/tealtiger/issues/434#issuecomment-5160027792)).

## Docker Compose deployment

This is a local demo deployment for the deterministic KYC primitives currently
implemented in this directory. It exposes document extraction and synthetic
sanctions screening; it is **not** a complete KYC decision workflow or a
production compliance service. Risk scoring and end-to-end orchestration remain
outside this example's scope.

From this directory, start the app with no API key or external service:

```bash
docker compose up --build
```

The service listens on `http://localhost:8000` by default. If that host port
is already in use, choose another host port without changing the application's
container port:

```bash
KYC_PORT=18000 docker compose up --build
# Then use http://localhost:18000/health
```

The service provides:

```bash
curl -fsS http://localhost:8000/health

curl -fsS -X POST http://localhost:8000/extract \
  -H 'Content-Type: application/json' \
  -d '{
    "document": {
      "document_type": "passport",
      "extracted_fields": {
        "first_name": "Jane",
        "last_name": "Testcase",
        "date_of_birth": "1985-03-15",
        "nationality": "ZZ",
        "document_number": "ZZ-TEST-000001",
        "document_expiry": "2029-01-01"
      }
    }
  }'

curl -fsS -X POST http://localhost:8000/sanctions \
  -H 'Content-Type: application/json' \
  -d '{"name":"Ivan Testovich Fixture","dob":"1961-02-02","nationality":"ZZ"}'
```

`/extract` always uses the deterministic extractor; it does not enable the
optional LLM path. `/sanctions` reads only the bundled synthetic fixture, not a
real sanctions database. Do not send real identity documents to this demo.

The demo has no authentication and the default port mapping is intentionally
bound to `127.0.0.1`. The application always listens on container port `8000`;
`KYC_PORT` changes only the host-side port. Do not expose it to a network
without adding appropriate access controls and reviewing the handling of
identity data.

The default Compose deployment starts only `app`. Optional vector databases and
LLM runtimes are intentionally not included because the current KYC example
does not connect to them.

To validate and clean up the deployment:

```bash
docker compose config
docker compose up --build -d --wait
curl -fsS http://localhost:8000/health
curl -fsS -X POST http://localhost:8000/extract -H 'Content-Type: application/json' -d '{"document":{"first_name":"Jane","last_name":"Testcase"}}'
curl -fsS -X POST http://localhost:8000/sanctions -H 'Content-Type: application/json' -d '{"name":"Ivan Testovich Fixture","dob":"1961-02-02","nationality":"ZZ"}'
docker compose down --volumes --remove-orphans
```

---

*Decision Agent (`#441`) authored by Senueren under the Quesen bureau, per `sib-bureau-external-affairs` doctrine §21 (Active Engagement). Document Extraction Agent (`#438`) and Sanctions Screening Agent (`#439`) added on top of it.*
