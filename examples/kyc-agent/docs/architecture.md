# KYC architecture

The [local demo](../README.md) provides two independent HTTP operations and a
Python decision function. `GET /health` reports service availability. There is
no endpoint that runs an application through the entire pipeline.

## Proposed workflow

The arrows show planned orchestration. Each TealTiger label represents the same
four controls, including on delivery to the analyst or the application.

```mermaid
flowchart TD
    A[Customer application] -->|TealTiger| E[Document extraction]
    E -->|TealTiger| S[Sanctions screening]
    S -->|TealTiger| R[Risk scoring - planned]
    R -->|TealTiger| D[Decision agent]
    D -->|TealTiger - approve| O[Approved application]
    D -->|TealTiger - escalate or reject| H[Human analyst]
```

A future orchestrator would retain the typed results for the case and pass only
what each recipient needs. The sequence shows successful checks. A denied
handoff stops before delivery.

```mermaid
sequenceDiagram
    participant A as Customer application
    participant G as TealTiger
    participant E as Document extraction
    participant S as Sanctions screening
    participant R as Risk scoring
    participant D as Decision agent
    participant H as Human analyst
    A->>G: Synthetic document
    G->>G: Scan PII, authorize tool, check budget, record audit event
    G->>E: Allowed document fields
    E->>G: ExtractedIdentity
    G->>G: Scan PII, authorize tool, check budget, record audit event
    G->>S: Full name, date of birth, nationality
    S->>G: SanctionsResult
    G->>G: Scan PII, authorize tool, check budget, record audit event
    G->>R: Screening result and permitted risk factors
    R->>G: RiskAssessment
    G->>G: Scan PII, authorize tool, check budget, record audit event
    G->>D: ExtractedIdentity, SanctionsResult, RiskAssessment
    D->>G: KYCDecision
    G->>G: Scan PII, authorize tool, check budget, record audit event
    alt Approve
        G->>A: Approval status
    else Escalate or reject
        G->>H: Decision, review reason and permitted evidence
    end
```

## Governance design

At each boundary, TealTiger would scan for personally identifiable information
(PII), remove fields outside the recipient's purpose, authorize the requested
tool and destination, and check the remaining budget before dispatch. An audit
event would record the case reference, action, policy outcome and cost without
copying raw documents. A blocked action or exhausted budget would be recorded
and the case held. If a check or audit write fails, delivery should stop.
The optional model call would need the same checks before sending any data.

Installing TealTiger does not activate these controls. The current decision
function creates an in-memory `audit_record` with the input hash, policy,
score, bands, overrides and timestamp. It does not persist a workflow audit
trail. Replaying a decision requires the original inputs and policy.

## Stage contracts and failures

The [Python interfaces](../src/interfaces/kyc_types.py) define the records
shared by the agents.

### 1. Customer application and extraction

`POST /extract` accepts a `document` JSON object. The deterministic mapper
returns `identity`, an `ExtractedIdentity` with names, birth date, nationality,
document details, optional address and confidence. Missing required values
become empty strings and lower confidence. Ambiguous dates remain verbatim.
Invalid requests and empty documents return HTTP 422 with a generic message.
Only the Python extractor offers optional Haystack enrichment. If it fails,
the deterministic extraction remains available.

### 2. Sanctions screening

`POST /sanctions` takes `name`, `dob` and `nationality`, corresponding to
`identity.full_name`, `date_of_birth` and `nationality`. It returns `result`,
a `SanctionsResult` with status, confidence and optional matched entity and
list source. The [local fixture](../tests/fixtures/sanctions_list.json) uses
synthetic OFAC, EU and UN entries. No live list is queried.

The screener compares normalized names and aliases. With default thresholds,
a best similarity below 0.85 is `clear`. A score of at least 0.95 with an
exact birth date is `exact_match`. All other hits at or above 0.85 are
`near_match`, including perfect names with missing dates. Nationality affects
confidence. A blank name, missing list file or invalid
JSON raises `SanctionsScreeningError`, which the adapter maps to HTTP 422.
The orchestrator should hold failed screenings and never treat errors as clear.

### 3. Risk scoring (planned)

The proposed scorer would combine screening evidence with country risk and
politically exposed person (PEP) status. A jurisdiction flagged by policy or
verified PEP status could raise risk and appear as `high_risk_country` or
`pep` in `factors`. No country table, PEP lookup or weights are implemented.
Callers currently supply a `RiskAssessment` stub with a `risk_score` from 0 to
1, a `risk_band` of `low`, `medium` or `high`, and factor labels. Missing or
unverified evidence should prompt review instead of a default low score.

### 4. Decision and analyst review

`make_decision(identity, sanctions, risk)` returns a `KYCDecision`. The default
policy combines 60% sanctions signal (0 for clear, 0.6 for near, 1 for exact)
with 40% risk score clamped to [0, 1]. The returned `risk_score` is this
composite. Scores below 0.4 approve, 0.4 through 0.8 escalate, and above 0.8
reject. An exact match always rejects. A near match or identity confidence
below 0.5 changes an otherwise approved case to escalation.

Both escalation and rejection set `requires_human_review`. The proposed
analyst queue would receive the decision, reasoning, `escalation_reason` and
permitted supporting evidence for review. Approval returns a status to the
application. If decision inputs are missing or analyst delivery fails, the
orchestrator should keep the case pending. No queue or analyst action is
implemented.
