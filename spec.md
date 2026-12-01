# SciAIGov — Governance Portal & Platform for Scientific AI Assets

**Status:** Implemented Prototype Specification (v0.6.2)  
**Branding & Design System:** Frontier Development Lab ([fdl.ai](https://fdl.ai)) — visual styling only (no custom DNS/SSL binding required)  
**Target Environment:** Single-Environment GCP Serverless (Unified Cloud Run) + Per-Community GitHub Repositories + BigQuery

---

## 1. Vision & Executive Summary

**SciAIGov** is a multi-community governance portal, curated registry, and GitOps platform for AI assets used across scientific domains. It enables **autonomous, self-governing scientific communities** — launching with **`helio-physics`** and **`lunar-mission-planning`** and expandable to any additional domains — to author, validate, peer-review, curate, version, and distribute AI assets — initially **Model Context Protocol (MCP) Servers**, **Agent Skills**, and **Execution Sandboxes** — under community-defined lifecycle workflows bounded by non-bypassable platform-wide safety, security, and scientific quality guardrails.

Every governed asset is exposed through deterministic, standards-compliant HTTP URLs so that any AI agent, coding assistant, or research workflow can discover, pin, and consume community-vetted assets with zero manual glue code.

**Prototype-First Posture:** This v1 architecture is deliberately streamlined into a **single environment** and a **single Cloud Run deployment unit** so the platform can be deployed, tested, and iterated in minutes with minimal cloud bureaucracy and **$0 idle cost**, while keeping clean internal module seams to scale out later without rewriting domain logic.

---

## 2. Core Architectural Principles

1. **Community Autonomy Within Platform Guardrails:** Each scientific community owns its own GitHub repository, membership, domain reviewers, taxonomy, and per-workflow-step review thresholds, while platform-level policy guardrails act as an immutable security and quality floor that community configurations can strengthen but never weaken.
2. **Dual-Mode GitOps Parity (GitHub-Native & UI-First):** Each community's GitHub repository is the single source of truth for its asset definitions and maturity state. GitHub-savvy developers can open PRs, trigger checks, and submit reviews directly in GitHub; domain scientists can execute the exact same GitOps lifecycle through an approachable FDL.ai-branded web UI without ever touching `git`.
3. **Strict Two-Backend Persistence:** All authoritative state resides strictly in **Google BigQuery** (users, RBAC, communities, policies, attestations, catalog index, audit logs, telemetry) and **per-community GitHub repositories** (asset definitions, maturity branches, PR history, immutable release tags). No secondary database or object-storage cache tier is required.
4. **Low-Bureaucracy Single-Unit Deployment:** A single Cloud Run service serves the UI, REST/MCP APIs, Artifact Delivery Gateway, and GitHub Webhook/Policy Gate directly on Cloud Run's built-in HTTPS URL — requiring no custom domains, no `fdl.ai` SSL certificates, no Load Balancer, no VPC Connector, no Pub/Sub, and no Terraform state management.
5. **Standards-First Agent Interoperability:** Asset manifests and consumption URLs conform to open ecosystem standards — Official MCP Registry (`server.json` & `v0.1` REST API), Agent Skills (`agentskills.io` `SKILL.md` + progressive disclosure), and OCI/Dockerfile conventions — so agents consume assets out of the box.
6. **Scientific Reproducibility & Extensible Polymorphic Core:** Every promoted version is immutably tagged and content-addressed, and asset schemas/gates/storage references are polymorphic from day one so future asset classes (agents, embeddings, datasets, hooks, principled guardrails, HPC execution targets, and science specs) plug in without schema rewrites.

---

## 3. Supported Asset Types & Manifest Contracts

The platform organizes assets into per-community **Registries** — one logical registry per asset kind (MCP Server Registry, Skills Registry, Execution Sandboxes Registry) with a unified cross-community discovery view.

### 3.1 Common Governance Envelope (`asset.yaml`)

Every asset directory in a community's GitHub repository MUST contain a common `asset.yaml` governance envelope alongside its kind-specific standard files. Using a shared envelope decouples governance, provenance, dependencies, and RBAC from asset-kind specifics and enables seamless addition of future asset kinds.

```yaml
apiVersion: sciaigov.fdl.ai/v1alpha1
kind: mcp_server # Extensible string: mcp_server | skill | sandbox | (future: agent, agent_template, embedding, data_asset, hook, guardrail, workflow_gate, science_spec)
id: solar-flare-mcp # Unique within (community, kind); lowercase [a-z0-9-], max 64 chars
community: helio-physics # Owning community slug (must match repository community)
version: 1.2.0 # Strict SemVer 2.0.0
maturity: PUBLIC # Authoritative maturity level matching the branch
title: Solar Flare Telemetry MCP Server
summary: Query real-time and historical SDO/GOES solar flare catalogs via MCP.
license: Apache-2.0 # Valid SPDX license identifier

authors:
  - name: Jane Doe
    user_id: usr_01JXYZ... # Platform user ID
    github: janedoe-astro # Optional linked GitHub handle
    orcid: 0000-0002-1825-0097 # Optional ORCID for scholarly attribution

maintainers:
  - usr_01JXYZ...

tags:
  - helio-physics
  - space-weather
  - telemetry
domain_taxonomy:
  - nasa.heliophysics.solar-physics

# Scholarly & technical references
references:
  homepage: https://fdl.ai/challenges/heliophysics
  repository: https://github.com/org/solar-flare-mcp
  doi: 10.5281/zenodo.1234567
  citation_bibtex: |
    @software{doe2026solarflare, ...}

# Future-proofing: typed dependency graph for composite assets, agents, hooks, guardrails
dependencies:
  - kind: sandbox
    community: helio-physics
    id: sunpy-cuda-env
    version_constraint: ">=1.0.0,<2.0.0"

# Future-proofing: external artifact/weight/dataset pointers (never commit large blobs to Git)
storage_refs: []
#  - role: weights | dataset | oci_image | archive
#    uri: gcs://bucket/path | oci://ghcr.io/... | doi:...
#    sha256: "..."
#    size_bytes: 1048576

# Lifecycle & provenance annotations (populated automatically on promotion/deprecation/retirement)
lifecycle:
  promoted_from_sha: "a1b2c3d4..."
  promotion_pr: 42
  promotion_pr_url: https://github.com/my-github-org/sciaigov-helio-physics/pull/42
  deprecated_at: null
  sunset_at: null
  replaced_by: null # e.g., "helio-physics/mcp_server/solar-flare-mcp-v2"
  deprecation_reason: null
  deprecated_versions: [] # Optional list of superseded prior SemVer tags marked deprecated

# Kind-specific entrypoint references
entrypoint:
  manifest: server.json # server.json | SKILL.md | Dockerfile
```

### 3.2 MCP Servers (`kind: mcp_server`)

Supports both **local** (stdio/packaged) and **remote** (Streamable HTTP / legacy SSE) MCP servers.

- **Standard Manifest:** Each MCP server asset MUST include a `server.json` conforming to the **Official MCP Registry JSON Schema** (`https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json` or latest pinned release).
- **Local MCP Servers:** Declare one or more entries in `packages[]` (`registryType`: `pypi`, `npm`, `oci`, `cargo`, `nuget`, `mcpb`; `identifier`; pinned `version`; `runtimeHint` such as `uvx`, `npx`, `docker`; `transport.type: "stdio"`; and typed `environmentVariables` with `isRequired` and `isSecret` flags).
- **Remote MCP Servers:** Declare one or more entries in `remotes[]` (`type: "streamable-http"` preferred, `"sse"` supported; HTTPS `url`; declared authentication requirements such as OAuth2/OIDC or Bearer header templates).
- **Platform Extension Block (`_meta["ai.fdl.sciaigov"]`):** Carries `community`, `maturity`, `deploymentMode` (`local_package` | `external_remote` | future `platform_hosted`), `healthcheckUrl`, `dataClassification`, and review attestation metadata.
- **Optional Companion Files:** `README.md` (usage examples), `tools.snapshot.json` (captured `tools/list` schema for review diffing and safety inspection).

### 3.3 Agent Skills (`kind: skill`)

Follows the open **[agentskills.io](https://agentskills.io)** specification verbatim so skills are natively consumable by Claude Code, Gemini CLI, Cursor, Codex, Antigravity, GitHub Copilot, and any compliant agent runtime.

- **Directory Contract:** The skill directory name MUST match the `name` field in `SKILL.md` frontmatter (`^[a-z0-9]+(-[a-z0-9]+)*$`, max 64 chars) and `asset.yaml`'s `id`.
- **Required File (`SKILL.md`):** YAML frontmatter with required `name` and `description` (≤1024 chars, describing both capability and trigger conditions for progressive discovery), optional `license`, `compatibility` (≤500 chars), `metadata`, and experimental `allowed-tools`, followed by structured Markdown instructions.
- **Optional Bundled Directories:**
  - `scripts/` — Executable helper scripts (Python, Bash, etc.)
  - `references/` — Detailed domain documentation, schemas, or formulas loaded on demand
  - `assets/` — Static templates, sample configs, or small schemas
- **Progressive Disclosure Compliance:** The platform generates lightweight per-community skill discovery indices containing only `name`, `description`, `version`, `maturity`, and fetch URLs, allowing agents to load full `SKILL.md` bodies and secondary files lazily.

### 3.4 Execution Sandboxes (`kind: sandbox`)

Initially represents reproducible container definitions anchored by a `Dockerfile`, structured to enable future execution across cloud and HPC compute backends.

- **Required Files:**
  - `Dockerfile` — Reproducible container build specification.
  - `sandbox.yaml` — Structured sandbox metadata complementing the Dockerfile:
    - `base_image_digest`: Pinned digest (required for `COMMUNITY` and `PUBLIC` promotion).
    - `architectures`: Supported targets (e.g., `["linux/amd64", "linux/arm64"]`).
    - `runtime_user`: Non-root user declaration (or explicit security waiver reason).
    - `resources`: Advisory/default compute profile (`cpu_min`, `memory_gb_min`, `gpu_required`, `gpu_arch`, `disk_gb_min`) — provisions directly for future orchestration on GCP Batch, AWS Batch, and Slurm.
    - `hpc_compatibility`: Metadata indicating Apptainer/Singularity compatibility (`writable_tmp_only`, `no_privileged_ops`, `mpi_flavor`).
    - `network_policy`: Expected runtime network posture (`isolated` | `restricted_egress` | `open`).
    - `prebuilt_image`: Optional immutable OCI reference (`ghcr.io/...` or GCP Artifact Registry digest).
- **Optional Build Context Files:** Small declarative dependency locks (`requirements.txt`, `pyproject.toml`, `uv.lock`, `environment.yml`, `entrypoint.sh`) stored within the asset directory (bounded by repository file-size guardrails).

---

## 4. Asset Lifecycle & Governance State Machine

### 4.1 Maturity States, Git Representation & Visibility Semantics

| State | Git Representation | Intended Purpose | Default Visibility | Consumable by Agents? |
| :--- | :--- | :--- | :--- | :--- |
| **`UNDER_DEVELOPMENT`** | Ephemeral per-asset branch `asset/<kind>/<id>/v<ver>` (no PR yet) | Active authoring, prototyping, early iteration (many concurrent assets supported) | Author, Community Developers & Admins | Authenticated (opt-in explicit `@under-development` / SHA only) |
| **`DRAFT`** | Same ephemeral branch + **GitHub Draft PR** targeting `community` or `public` | Feature-complete candidate for internal community testing | All members of owning community | Authenticated community tokens (`@draft`) |
| **`UNDER_REVIEW`** | Same PR marked **Ready for Review** targeting `community` or `public` | Release candidate undergoing formal peer review & guardrail checks | All members of owning community (Reviewers highlighted) | Authenticated community tokens (`@under-review`, testing only) |
| **`COMMUNITY`** | Single protected branch **`community`** + immutable annotated tag `<kind>/<id>/v<ver>` | Curated, vetted asset approved for routine community use | All members of owning community (and authorized partner communities) | Authenticated community tokens (`@community` or `@vX.Y.Z`) |
| **`PUBLIC`** | Single protected branch **`public`** + immutable annotated tag `<kind>/<id>/v<ver>` | Globally curated asset approved for open scientific and public AI agent use | Public (unauthenticated read allowed) | Public unauthenticated & authenticated (`@public` or `@vX.Y.Z`) |
| **`DEPRECATED`** | In-place `asset.yaml` update on **`community`** or **`public`** + tag `<kind>/<id>/v<ver>-deprecated` | Superseded or discouraged; retained for scientific reproducibility without mixing visibility tiers | Same visibility as current branch (`COMMUNITY` or `PUBLIC`) | Yes (existing channel URLs keep working with RFC 8594 deprecation headers) |
| **`RETIRED`** | Removal PR deleting asset dir from **`community`**/`public` + immutable archive tag `retired/<kind>/<id>/v<ver>` + BigQuery history/tombstone | End-of-life, archived, or revoked (e.g., critical vulnerability) | Metadata & full review history visible in BigQuery/UI; hidden from active discovery | Blocked on channel URLs; pinned `@vX.Y.Z`/SHA access obeys EOL vs. hard-tombstone policy |

### 4.2 State Transition Matrix

```mermaid
stateDiagram-v2
    [*] --> UNDER_DEVELOPMENT : Create Asset
    UNDER_DEVELOPMENT --> DRAFT : Submit Draft (PR)
    DRAFT --> UNDER_DEVELOPMENT : Return to Dev (PR)
    DRAFT --> UNDER_REVIEW : Request Review (PR)
    UNDER_REVIEW --> DRAFT : Changes Requested / Reject (PR)
    UNDER_REVIEW --> COMMUNITY : Community Quorum + Guardrails (PR)
    UNDER_REVIEW --> PUBLIC : Fast-Track Public Quorum + Guardrails (PR)
    COMMUNITY --> UNDER_REVIEW : Nominate for Public (PR)
    COMMUNITY --> PUBLIC : Public Quorum + Guardrails (PR)
    COMMUNITY --> DEPRECATED : Deprecate (PR)
    PUBLIC --> DEPRECATED : Deprecate (PR)
    DEPRECATED --> COMMUNITY : Reinstate (PR + Re-validate)
    DEPRECATED --> PUBLIC : Reinstate (PR + Re-validate)
    DEPRECATED --> RETIRED : Retire (PR)
    COMMUNITY --> RETIRED : Emergency Revocation (Admin PR)
    PUBLIC --> RETIRED : Emergency Revocation (Admin PR)
```

**Fast-Track `UNDER_REVIEW -> PUBLIC` Policy:** Direct promotion from `UNDER_REVIEW` to `PUBLIC` is **enabled as a first-class workflow transition** so mature open-science assets do not require redundant staging through `COMMUNITY`. Fast-track promotions MUST still satisfy all `PUBLIC`-tier automated guardrails and the `UNDER_REVIEW -> PUBLIC` peer-review quorum configured for that community. Communities may optionally disable fast-track in their `community-policy.yaml`.

**Allowed Workflow Transitions & Required Actors:**

| Workflow Step (`source -> target`) | Initiator Roles | Approver / Gate Requirement (Configurable per Step) |
| :--- | :--- | :--- |
| `[*] -> UNDER_DEVELOPMENT` | Developer, Community Admin | Schema lint passes |
| `UNDER_DEVELOPMENT -> DRAFT` | Developer, Community Admin | Schema + static validation passes (default quorum: `0`, configurable) |
| `DRAFT -> UNDER_REVIEW` | Developer, Community Admin | All automated checks pass; release version frozen (default quorum: `0`, configurable) |
| `UNDER_REVIEW -> DRAFT` | Reviewer, Developer, Community Admin | Review feedback recorded |
| `UNDER_REVIEW -> COMMUNITY` | Developer, Reviewer, Community Admin | Community automated checks + per-step peer-review quorum (initial default: **`3`**, SoD enforced) |
| `UNDER_REVIEW -> PUBLIC` *(Fast-Track)* | Developer, Reviewer, Community Admin | Full `PUBLIC` automated guardrails + per-step peer-review quorum (initial default: **`3`**, SoD enforced) |
| `COMMUNITY -> PUBLIC` | Developer, Reviewer, Community Admin | Full `PUBLIC` automated guardrails + per-step peer-review quorum (initial default: **`3`**, SoD enforced) |
| `COMMUNITY\|PUBLIC -> DEPRECATED` | Developer (maintainer), Community Admin, Platform Admin | Mandatory `deprecation_reason` (optional `sunset_at`, `replaced_by`) |
| `DEPRECATED -> COMMUNITY\|PUBLIC` | Developer, Reviewer, Community Admin | Full re-validation + per-step reinstatement quorum (initial default: **`3`**) |
| `DEPRECATED -> RETIRED` | Community Admin, Platform Admin | Sunset elapsed or admin approval |
| `COMMUNITY\|PUBLIC -> RETIRED` | Community Admin, Platform Admin | **Emergency Takedown** (CVE, credential leak, license/safety violation); mandatory incident reason & audit entry |

### 4.3 Versioning, Coexistence & Reproducibility

- **SemVer Enforcement:** Every promoted release to `COMMUNITY` or `PUBLIC` MUST increment its SemVer (`MAJOR.MINOR.PATCH`) monotonically; already-published `(community, kind, id, version)` tuples are **strictly immutable**.
- **Unlimited Concurrent Development & Version Coexistence:** Multiple developers and reviewers can work on different assets—or different versions of the same asset—simultaneously on isolated ephemeral branches (`asset/<kind>/<asset_id>/v<semver>`). For example, `v1.0.0` can be `PUBLIC` on `public`, `v1.1.0` can be `COMMUNITY` on `community`, and `v1.2.0` can be `UNDER_REVIEW` in an open PR from `asset/<kind>/<asset_id>/v1.2.0`, all without colliding.
- **Exclusive Active Branch Ownership (`community` vs. `public`):** A specific `(asset_id, version)` lives on *either* `community` *or* `public`, never duplicated on both (preventing stale copies during deprecation or retirement). When an asset graduates `COMMUNITY -> PUBLIC`, an automated follow-up removes that exact version from `community` (if `community` is still on that version), while the Artifact Delivery Gateway transparently resolves `@community` to the latest version at `COMMUNITY` **or** `PUBLIC` so community consumers never break upon promotion.
- **Immutable Annotated Git Tags:** Upon merging a promotion, deprecation, or retirement PR, the platform creates immutable annotated Git tags inside the community's repository:
  - Release tag: `<kind>/<asset_id>/v<semver>` (e.g., `skill/solar-flare-triage/v1.2.0` inside `sciaigov-helio-physics`).
  - Deprecation tag: `<kind>/<asset_id>/v<semver>-deprecated`.
  - Retirement archive tag: `retired/<kind>/<asset_id>/v<semver>` (pointing to the last active commit before removal so Git retains the full tree forever without needing a separate `retired` branch).
- **Tombstone Policy on Retirement:** Retiring an asset removes it from `public`/`community` branches and default discovery indices while preserving its immutable Git tags and full BigQuery history. For standard EOL retirement, pinned version URLs (`@v1.2.0`) remain readable with `X-SciAIGov-Status: RETIRED` warnings for published paper reproducibility. For security/legal emergency revocations (`revocation_mode: hard_tombstone`), artifact payload downloads return `410 Gone` with a machine-readable security advisory JSON payload.

### 4.4 Permanent Peer-Review Preservation (3-Layer Provenance)

Peer reviews are permanent scientific artifacts and MUST NEVER be lost when an ephemeral `asset/...` branch is deleted after a PR merges. Every review is preserved across three independent layers:

1. **GitHub Pull Request Archive:** Deleting a merged ephemeral head branch on GitHub only removes the branch pointer; GitHub permanently retains the merged PR, every review decision, all inline code comments, conversation history, and Policy Gate check runs. `asset.yaml` (`lifecycle.promotion_pr`, `lifecycle.promotion_pr_url`) and BigQuery permanently link each release back to its PR.
2. **BigQuery Immutable Review Ledger (`review_attestations`):** Both **UI-submitted** reviews and **GitHub-native** PR reviews/inline comments (captured via `pull_request_review` and `pull_request_review_comment` webhooks) are permanently appended to BigQuery with reviewer identity (`user_id`, `github_user_id`, `orcid`), decision, full comment text, inline review comments, structured checklist answers, and reviewed `head_sha`. The Portal UI renders a permanent **"Peer Reviews & Provenance"** timeline on every version (including `DEPRECATED` and `RETIRED` assets).
3. **In-Git Portable Provenance (Annotated Tags & Merge Trailers):** The merge commit and immutable annotated release tag (`<kind>/<asset_id>/v<semver>`) embed structured provenance trailers (`Reviewed-by`, `ORCID`, `PR-Number`, `Quorum`, `Policy-Gate`, review ledger digest) directly in Git's object graph—making even a standalone `git show <tag>` self-documenting without cluttering `agentskills.io` asset directories.

---

## 5. Multi-Tenancy, Identity & Role-Based Access Control (RBAC)

### 5.1 Initial Seed Communities

The platform launches with two pre-configured, independently governed scientific communities (seeded automatically by `./scripts/deploy.sh`):

| Community Slug | Display Name | GitHub Repository | Domain Focus | Accent Token | Default Review Quorum (All Review Steps) |
| :--- | :--- | :--- | :--- | :--- | :---: |
| **`helio-physics`** | Heliophysics | `<github_org>/sciaigov-helio-physics` | Solar physics, space weather, CME forecasting, magnetosphere & thermosphere modeling | Solar Amber `#FFB020` | **3** (configurable per workflow step) |
| **`lunar-mission-planning`** | Lunar Mission Planning | `<github_org>/sciaigov-lunar-mission-planning` | Lunar PSR mapping, trajectory & traverse planning, landing site selection, rover/lander autonomy | Electric Cyan `#00D1FF` | **3** (configurable per workflow step) |

Additional communities can be created dynamically by any `PLATFORM_ADMIN` via the UI or `./scripts/community-provision.sh`.

### 5.2 Lightweight Identity & GitHub Linking (Zero IdP Bureaucracy)

To avoid multi-day OAuth consent-screen and GCP Identity Platform setup bureaucracy during testing and iteration, authentication uses a single clean `AuthProvider` abstraction:

- **Primary Sign-In — GitHub OAuth (Reusing the SciAIGov GitHub App):** A single GitHub App handles BOTH GitHub OAuth user sign-in AND repository/PR/webhook operations! Signing in automatically links the user's immutable numeric **`github_user_id`** to their internal `user_id` (ULID) in BigQuery, immediately bridging UI actions and direct GitHub PR reviews.
- **Non-GitHub Scientists (UI-Only Mode):** Scientists who do not link a GitHub account (or use future Google/ORCID login) can still browse, author, review, and approve assets entirely through the UI; actions are executed against GitHub by the **SciAIGov GitHub App** with signed provenance trailers (`X-SciAIGov-Actor-Id`, `X-SciAIGov-Role`, `X-SciAIGov-Attestation-Sig`) and recorded in BigQuery.
- **Optional Single-Operator Testing Mode (`auth.dev_persona_switcher` in `config.yaml`):** When explicitly enabled for solo prototyping/demos, lets an authenticated Platform Admin impersonate seeded test personas (e.g., `dev-alice`, `reviewer-bob`, `reviewer-carol`, `reviewer-dave`, `scientist-eve`) directly from a banner in the UI so you can end-to-end test all 5 RBAC roles, Separation of Duties, and 3-reviewer quorums single-handedly in seconds. *(Disabled cleanly with one boolean flag when opening up to real external users.)*
- **Machine & Agent Identities:** Scoped **Personal Access Tokens (PATs)** / **Community Service Tokens** (hashed with HMAC-SHA256, prefixed `sciaigov_...`) allow AI agents and CLI scripts to fetch non-public (`COMMUNITY`/`DRAFT`) assets via `Authorization: Bearer ...`.
- **Future IdP Seam:** Adding Google Sign-In, ORCID OIDC, or GCP Identity Platform later is a drop-in `AuthProvider` implementation with zero schema changes (`users.email` and `users.orcid` columns already exist).

### 5.3 Roles & Multi-Community Scoping

Every role except `PLATFORM_ADMIN` is scoped to a specific `(user_id, community_id)` tuple. A user may belong to multiple communities with different roles in each, and may hold multiple roles within one community.

1. **`PLATFORM_ADMIN` (Global):** Manages platform-wide policy guardrails (floors), creates/suspends communities, provisions community GitHub repositories, appoints initial Community Administrators, inspects global audit logs, and executes emergency revocations.
2. **`COMMUNITY_ADMIN` (Per-Community):** Manages community profile/branding, community membership & role assignments, per-workflow-step review quorums and guardrail extensions (strictly `>=` platform floor), and community-level deprecation/retirement.
3. **`REVIEWER` (Per-Community):** Reviews promotion PRs (via GitHub or UI), issues binding Approve / Request Changes decisions, runs manual evaluation checklists, and verifies scientific/safety quality.
4. **`AI_ASSET_DEVELOPER` (Per-Community):** Creates new assets, edits assets in `UNDER_DEVELOPMENT`/`DRAFT`, submits promotion PRs to `UNDER_REVIEW`, `COMMUNITY`, or `PUBLIC`, and proposes deprecations for assets they maintain.
5. **`SCIENCE_USER` (Per-Community):** Discovers, inspects, and consumes `COMMUNITY`, `PUBLIC`, and `DRAFT` (read-only) assets via UI or agent URLs; submits issue reports and usage feedback.
6. **`PUBLIC_VISITOR` (Implicit / Unauthenticated):** Read-only browsing and agent URL consumption of `PUBLIC` (and public `DEPRECATED`) assets only.

### 5.4 Permission Matrix & Separation of Duties

| Capability | Public Visitor | Science User | AI Asset Developer | Reviewer | Community Admin | Platform Admin |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| Browse & consume `PUBLIC` assets | Yes | Yes | Yes | Yes | Yes | Yes |
| Browse & consume `COMMUNITY` / `DRAFT` assets | No | Community | Community | Community | Community | Global (Audit) |
| Author / edit `UNDER_DEVELOPMENT` & `DRAFT` assets | No | No | Community | No* | Community | Emergency only |
| Open promotion PR (`DRAFT -> UNDER_REVIEW -> COMMUNITY/PUBLIC`) | No | No | Community | Community | Community | Yes |
| Cast binding peer-review approval | No | No | No* | Community | Community | No* (unless also Reviewer) |
| Deprecate owned/community asset | No | No | Own assets | No | Community | Global |
| Emergency revoke (`-> RETIRED`) | No | No | No | No | Community | Global |
| Manage community members & roles | No | No | No | No | Community | Global |
| Configure per-step review quorums & community guardrails (`>=` floor) | No | No | No | No | Community | Global |
| Configure platform guardrail floors & provision communities | No | No | No | No | No | Global |

*\*Unless the user also holds that role explicitly in the community.*

**Mandatory Separation of Duties (SoD) Invariants:**
- An asset's PR author or any commit author in the promotion diff **cannot** count toward the required peer-review quorum for that transition (enforced at both Platform API and GitHub Policy Gate layers).
- Quorum deduplication is computed by canonical `user_id` — approving both in GitHub and in the UI counts as **one** approval.

---

## 6. Policy Guardrails & Validation Pipeline

### 6.1 Monotonic Two-Tier, Per-Workflow-Step Policy Model

Governance rules are configured per **`(asset_kind, source_maturity, target_maturity)` workflow step** and stored as declarative, versioned policy documents in BigQuery (`policy_rules_versions`), with read-only mirrors synced to `.sciaigov/platform-policy.yaml` and `.sciaigov/community-policy.yaml` inside each community's GitHub repository.

- **Platform Floor (`scope = GLOBAL`):** Established by `PLATFORM_ADMIN`. Defines absolute non-bypassable minimums per workflow step.
- **Community Policy (`scope = COMMUNITY`):** Established by `COMMUNITY_ADMIN`. Independently configures peer-review quorums (`min_peer_approvals`), optional fast-track enablement, custom review checklists, and additional checks **for each workflow step**, bounded below by the Platform Floor.
- **Effective Policy Resolution (`effective = merge_strictest(platform_floor, community_policy)`):**
  - Numeric thresholds (`min_peer_approvals`): `max(platform_floor, community_value)`.
  - Required automated checks & gates: `union(platform_checks, community_checks)`.
  - Allowed lists (`allowed_spdx_licenses`, `allowed_base_registries`): `intersection(platform_allowed, community_allowed)`.
  - Boolean safety flags (`require_non_root_sandbox`, `block_critical_cves`, `enforce_sod`): logical `OR`.

**Platform Floor vs. Initial Seeded Community Defaults (`helio-physics` & `lunar-mission-planning`):**

| Workflow Step (`source -> target`) | Platform Floor (Non-Bypassable Min Quorum) | Initial Community Default Quorum (Configurable by Community Admin) | Mandatory Platform Automated Guardrails |
| :--- | :---: | :---: | :--- |
| `UNDER_DEVELOPMENT -> DRAFT` | `0` | `0` *(configurable `>= 0`)* | Envelope schema (`asset.yaml`), kind schema (`server.json`/`SKILL.md`/`Dockerfile`), secret scan |
| `DRAFT -> UNDER_REVIEW` | `0` | `0` *(configurable `>= 0`)* | All `DRAFT` checks + SemVer uniqueness + license SPDX check + static analysis |
| `UNDER_REVIEW -> COMMUNITY` | `>= 1` (`Reviewer`, SoD) | **`3`** *(configurable `>= 1`)* | All `UNDER_REVIEW` checks + security/prompt-injection lint + Dockerfile lint (and optional Cloud Build CVE scan) + remote MCP TLS/reachability probe |
| `UNDER_REVIEW -> PUBLIC` *(Fast-Track)* | `>= 2` (`Reviewer`, SoD) | **`3`** *(configurable `>= 2`)* | Full `PUBLIC` checks (pinned base digests, non-root sandbox, docs completeness, optional Cloud Build SBOM/CVE check) |
| `COMMUNITY -> PUBLIC` | `>= 2` (`Reviewer`, SoD) | **`3`** *(configurable `>= 2`)* | Full `PUBLIC` checks (same as fast-track `PUBLIC`) |
| `DEPRECATED -> COMMUNITY\|PUBLIC` | `>= 1` (`Reviewer`, SoD) | **`3`** *(configurable `>= 1`)* | Full target-state re-validation |

### 6.2 Automated Validation Suite (In-Process Fast Runners + Optional Deep Scan)

All core validators run directly in-process inside the unified Cloud Run service (completing in seconds with zero extra GCP job infrastructure):

1. **Common Validators (all asset kinds):**
   - `envelope-schema`: Validates `asset.yaml` JSON Schema, `id`/path consistency, `community` slug matching the repository's registered community, and single-asset scope (a promotion PR MUST NOT modify files outside `assets/<kind>/<id>/`).
   - `secret-scan`: Scans changed files for leaked API keys, tokens, and private keys (built-in regex/entropy scanner or bundled `gitleaks` binary).
   - `license-spdx`: Verifies declared SPDX identifier and license file presence for `PUBLIC`.
   - `semver-monotonicity`: Ensures version exceeds prior published versions and tag does not collide.
   - `size-and-binary-guard`: Prevents committing large binaries/weights directly to Git (directs users to `storage_refs`).
2. **MCP Server Validators:**
   - `mcp-schema`: Validates `server.json` against the official MCP Registry JSON Schema.
   - `mcp-package-verify`: Verifies referenced PyPI/npm/OCI package exists at the pinned version.
   - `mcp-remote-probe`: Resolves DNS, rejects private/loopback/link-local IP ranges in application code (SSRF protection blocking `169.254.169.254` and RFC1918), verifies HTTPS/TLS certificate validity, and optionally runs a lightweight MCP `initialize`/`tools/list` probe.
3. **Agent Skill Validators:**
   - `agentskills-spec`: Enforces `agentskills.io` rules (`SKILL.md` frontmatter fields, `name` regex == folder name, `description` length ≤1024, `compatibility` ≤500).
   - `skill-link-integrity`: Verifies all relative links to `scripts/`, `references/`, `assets/` exist inside the skill directory (no path traversal `../`).
   - `skill-static-safety`: Runs static checks (`ruff`/`bandit` rules for Python, `shellcheck` if bundled) on `scripts/` and heuristic checks for prompt injection, covert exfiltration, or destructive shell commands in `SKILL.md`.
4. **Execution Sandbox Validators:**
   - `dockerfile-lint`: Runs bundled `hadolint` / static Dockerfile AST checks (pinned base image digests for `COMMUNITY`/`PUBLIC`, non-root `USER`, no secrets in `ARG`/`ENV`, valid `sandbox.yaml`).
   - `sandbox-build-and-scan` *(optional, controlled by `validation.enable_sandbox_cloud_build` in `config.yaml`; default `false` in prototype mode)*: When enabled, triggers an ephemeral Cloud Build Kaniko + Trivy scan asynchronously and posts the result back to the GitHub Check Run.

### 6.3 Defense-in-Depth Enforcement

Guardrails are enforced at **two independent boundaries** so neither the UI nor direct GitHub interaction can bypass them:
1. **Platform API Pre-flight:** Blocks invalid UI submissions with immediate actionable feedback before opening or merging PRs.
2. **GitHub Branch Protection + SciAIGov Policy Gate Check Run:** On every community repository, the two long-lived curated branches (**`community`** and **`public`**) are protected branches requiring Pull Requests and the **`sciaigov/policy-gate`** Check Run emitted exclusively by the SciAIGov GitHub App. In-flight transitions (`DRAFT <-> UNDER_REVIEW`) are evaluated via GitHub `pull_request` (`opened`, `ready_for_review`, `converted_to_draft`, `synchronize`) webhooks; if a PR is marked Ready for Review before `DRAFT -> UNDER_REVIEW` guardrails pass, `sciaigov/policy-gate` fails with actionable diagnostics (and can optionally revert the PR to Draft).

---

## 7. Agent-First Consumption & URL Contracts

Every governed asset is immediately usable by AI agents, coding assistants, and CLI tooling through deterministic HTTPS URLs served directly by the Cloud Run service (`https://<cloud-run-url>`).

### 7.1 Canonical Addressing Scheme

```text
https://<platform-host>/assets/{community}/{kind}/{asset_id}@{ref}/{artifact_path}
```

Where `{ref}` is one of:
- **Curated channel (mutable pointer):**
  - `public`: resolves to the current asset on the `public` branch (including in-place `DEPRECATED` public assets, with deprecation headers).
  - `community`: resolves to the latest curated asset at `COMMUNITY` **or** `PUBLIC` maturity (so community consumers never break when an asset graduates to `PUBLIC`).
- **In-flight channel (authenticated testing only):** `under-review`, `draft`, `under-development` (resolves via BigQuery `catalog_assets` to the active ephemeral branch `asset/<kind>/<asset_id>/v<ver>` for that asset).
- **Pinned release version (immutable):** `v1.2.0` (resolves via immutable Git tag `<kind>/<asset_id>/v1.2.0` in `sciaigov-{community}`).
- **Exact Git commit SHA (immutable):** 40-char SHA (strictest reproducibility pinning).

### 7.2 Protocol-Specific Consumption Endpoints

1. **Official MCP Registry REST API (`v0.1` compatible):**
   - Global public catalog: `GET /api/mcp/v0.1/servers` (`limit`, `cursor`, `search`, `version=latest`, `updated_since`)
   - Community-scoped catalog: `GET /api/communities/{community}/mcp/v0.1/servers?maturity=community|public`
   - Server version detail: `GET /api/mcp/v0.1/servers/{encodedServerName}/versions/{version|latest}`
   - Direct manifest URL: `GET /assets/{community}/mcp_server/{asset_id}@{ref}/server.json`
   - Client config generator: `GET /assets/{community}/mcp_server/{asset_id}@{ref}/client-config?client=claude|cursor|gemini|vscode`
2. **Agent Skills (`agentskills.io` compatible):**
   - Community progressive-disclosure index (lightweight `name` + `description` + URLs only):  
     `GET /assets/{community}/skill/index.json?maturity=public`
   - Direct `SKILL.md` fetch:  
     `GET /assets/{community}/skill/{asset_id}@{ref}/SKILL.md`
   - Individual bundled resource fetch (lazy loading):  
     `GET /assets/{community}/skill/{asset_id}@{ref}/files/{relative_path}`
   - Portable archive bundle:  
     `GET /assets/{community}/skill/{asset_id}@{ref}/bundle.tar.gz` (and `.zip`)
   - File manifest with per-file SHA-256 checksums:  
     `GET /assets/{community}/skill/{asset_id}@{ref}/manifest.json`
3. **Execution Sandboxes:**
   - Direct `Dockerfile`:  
     `GET /assets/{community}/sandbox/{asset_id}@{ref}/Dockerfile`
   - Structured sandbox profile:  
     `GET /assets/{community}/sandbox/{asset_id}@{ref}/sandbox.yaml`
   - Full build context tarball (`docker build <url>` compatible):  
     `GET /assets/{community}/sandbox/{asset_id}@{ref}/context.tar.gz`
4. **Common Metadata Endpoint (all kinds):**
   - `GET /assets/{community}/{kind}/{asset_id}@{ref}/asset.yaml` (and `?format=json`)

### 7.3 HTTP Headers, Authentication & In-Memory Caching

- **Governance Response Headers:** Every artifact response includes `X-SciAIGov-Community`, `X-SciAIGov-Kind`, `X-SciAIGov-Version`, `X-SciAIGov-Maturity`, `X-SciAIGov-Commit-SHA`, and `X-SciAIGov-Digest`; `DEPRECATED` assets emit RFC 8594 `Deprecation: true`, `Sunset`, `Link` (`rel="successor-version"`), and `Warning`; `RETIRED` assets emit `X-SciAIGov-Status: RETIRED` (or `410 Gone` for hard security tombstones).
- **Access Control:** `PUBLIC` artifacts require no auth; non-public channels require `Authorization: Bearer <token>` validated against community membership in BigQuery.
- **Lightweight Rate-Limit Shield:** To avoid hitting GitHub API rate limits without adding GCS buckets or Cloud CDN, the Cloud Run service maintains a bounded **in-memory LRU/TTL cache** (`cachetools`: immutable pinned refs `@vX.Y.Z`/`@sha` cached for 1 hour; mutable channel refs `@public`/`@community` cached for 60 seconds and immediately evicted on webhook merge events) and sets standard HTTP `ETag` and `Cache-Control` headers (`private, no-store` for non-public channels).

---

## 8. Storage & GitOps Architecture

### 8.1 Authoritative Storage Boundaries

The platform strictly uses **two authoritative storage backends** (and zero auxiliary databases or cache buckets):

| Backend | Authoritative For | Rationale |
| :--- | :--- | :--- |
| **Per-Community GitHub Repositories** (`<org>/sciaigov-<community_slug>`) | Asset definitions (`asset.yaml`, `server.json`, `SKILL.md`, `Dockerfile`, bundled scripts/references), maturity branch state, immutable version Git tags, promotion PR history, GitHub-native code reviews, CI check records, mirrored policy snapshots | Complete community isolation & autonomy, clean GitHub team permissions, full Git provenance, diffability, branch protection, native developer workflow |
| **Google BigQuery** (`sciaigov` — **sole metadata & governance database**) | User profiles & identity links (`github_user_id`, ORCID), community registry & repo mappings, RBAC role assignments, per-step platform/community guardrail policies, API tokens, UI-submitted review attestations, immutable governance audit logs, materialized catalog search index (synced via webhook), usage/adoption telemetry | Serverless GCP-native, $0 idle cost, unified SQL governance & analytics, built-in auditability |

### 8.2 Per-Community GitHub Repository Topology & GitOps Protocol

#### Repository Naming, Visibility & Provisioning
- **Naming Convention:** `<github_org>/sciaigov-<community_slug>` (e.g., `<org>/sciaigov-helio-physics`, `<org>/sciaigov-lunar-mission-planning`). Each community record in BigQuery stores its immutable numeric `github_repo_id`, `github_repo_full_name`, and `repo_visibility`.
- **Repository Visibility & Pre-Publication Privacy:** Because GitHub does not offer per-branch read ACLs, communities working with pre-publication assets in `asset/*` branches or `community` default to **`private`** GitHub repositories (or `public` if configured in `config.yaml` for open-science testing). The Cloud Run service authenticates via the **SciAIGov GitHub App** and exposes **only the `public` branch** (and public immutable tags) unauthenticated to global agents and visitors.
- **Single GitHub App Across All Communities:** One **SciAIGov GitHub App** installed on the target GitHub organization (or personal testing account!) handles OAuth login, repo provisioning, PR operations, Policy Gate Check Runs, and webhooks, routing each incoming webhook by `repository.id -> community_id` in BigQuery.

#### Repository Directory Layout (Per Community)

```text
sciaigov-<community_slug>/
├── .sciaigov/
│   ├── platform-policy.yaml               # Read-only mirror of Platform Floor guardrails (auto-synced by platform)
│   └── community-policy.yaml              # Community metadata & per-step workflow guardrail configuration
└── assets/
    ├── mcp_server/
    │   └── <asset_id>/
    │       ├── asset.yaml
    │       ├── server.json
    │       └── README.md
    ├── skill/
    │   └── <asset_id>/                    # Directory name == SKILL.md `name` (agentskills.io compliant)
    │       ├── asset.yaml
    │       ├── SKILL.md
    │       ├── scripts/
    │       ├── references/
    │       └── assets/
    └── sandbox/
        └── <asset_id>/
            ├── asset.yaml
            ├── sandbox.yaml
            ├── Dockerfile
            └── ... (small build context files)
```

*(Note: Because validation runs directly inside the platform's Policy Gate webhook handler on every PR event, community repositories do not even need to maintain or debug GitHub Actions YAML files in v1 — reducing setup friction even further while still emitting native GitHub Check Runs!)*

#### Concurrent GitOps Branching & PR Lifecycle (2 Long-Lived Branches + Ephemeral Asset Branches)

To allow unlimited developers and reviewers to work on different assets (and multiple versions of the same asset) concurrently without cross-asset merge conflicts, each community repository uses **only two long-lived protected branches** (`community` and `public`) combined with **ephemeral per-asset branches**, **GitHub's native Draft/Ready PR lifecycle**, and **immutable annotated Git tags**:

1. **In-Flight Authoring & Review (`UNDER_DEVELOPMENT`, `DRAFT`, `UNDER_REVIEW`):**
   - **Per-Asset Working Branch:** Each asset version being developed gets its own isolated branch `asset/<kind>/<asset_id>/v<semver>` branched off its target curated branch (`community` for normal progression, or `public` for fast-track).
   - **`UNDER_DEVELOPMENT`:** Developer pushes commits freely to `asset/<kind>/<asset_id>/v<semver>` (`asset.yaml: maturity: UNDER_DEVELOPMENT`); no PR is open yet.
   - **`DRAFT`:** Author opens a **GitHub Draft PR** targeting `community` or `public` (`asset.yaml: maturity: DRAFT`, label `status:draft`). Automated `DRAFT` validators run on every push.
   - **`UNDER_REVIEW`:** Author marks the PR **"Ready for Review"** (`asset.yaml: maturity: UNDER_REVIEW`, label `status:under-review`). Reviewers submit native GitHub PR reviews (or UI reviews) and `sciaigov/policy-gate` verifies single-asset path scope (`assets/<kind>/<asset_id>/` only), automated guardrails, Separation of Duties, and the community's per-step quorum (default `3`).
   - **Rework Loop (`UNDER_REVIEW -> DRAFT`):** If reviewers request changes, toggling the PR back to **Draft PR** keeps 100% of inline review comments, diff threads, and history intact—zero branch renaming or orphaned PRs.
   - **Target Switching (e.g., deciding to fast-track to `PUBLIC` mid-flight):** If a branch originally rooted on `community` is switched to target `public`, the platform (or `sciaigov promote` CLI) automatically re-roots only `assets/<kind>/<asset_id>/` onto a clean branch off `public` so unrelated `COMMUNITY`-only assets never leak into `public`.

2. **Curated Promotion & Merge (`COMMUNITY`, `PUBLIC`):**
   - **Merge into `community` or `public`:** Once `sciaigov/policy-gate` is green, merging the PR promotes the asset into `community` or `public` and deletes the ephemeral source branch (while GitHub permanently retains the closed/merged PR and all reviews).
   - **Post-Merge Automation:** The merge webhook handler:
     1. Creates the immutable annotated release tag `<kind>/<asset_id>/v<semver>` embedding structured peer-review provenance trailers (`Reviewed-by`, `ORCID`, `PR-Number`, `Quorum`, `Policy-Gate`).
     2. Persists all review attestations and updates BigQuery `catalog_assets` + evicts the in-memory cache entry.
   - **Promoting `COMMUNITY -> PUBLIC`:** Because `community` holds `COMMUNITY`-only assets that must not leak into `public`, promoting an asset from `COMMUNITY` to `PUBLIC` opens a **Single-Asset Scoped Promotion PR** from an ephemeral branch `promote/<kind>/<asset_id>/v<semver>` rooted off `public` containing ONLY `assets/<kind>/<asset_id>/` copied from `community` (with `asset.yaml` updated to `maturity: PUBLIC` and `lifecycle.promoted_from_sha`). Upon merge into `public`, an automated cleanup commit removes that exact version from `community` (leaving `community` untouched if a newer `vNext` is already there).

3. **End-of-Life Without Extra Branches (`DEPRECATED`, `RETIRED`):**
   - **`DEPRECATED` (In-Place on `community` or `public`):** A PR against the asset's current branch updates `asset.yaml` in place (`maturity: DEPRECATED`, `deprecation_reason`, `sunset_at`, `replaced_by`) and creates immutable tag `<kind>/<asset_id>/v<semver>-deprecated`. This preserves `COMMUNITY` vs. `PUBLIC` visibility boundaries and keeps `@public`/`@community` URLs working with RFC 8594 deprecation warnings.
   - **`RETIRED` (Removal PR + Immutable Tag + BigQuery History):** An Admin PR against `community` or `public` removes `assets/<kind>/<asset_id>/` (with `SciAIGov-Transition: ->RETIRED` trailer). On merge, the platform creates immutable archive tag `retired/<kind>/<asset_id>/v<semver>` pointing to the last active commit and records `RETIRED` + `revocation_mode` (`eol` | `hard_tombstone`) in BigQuery. Active branches remain clean while full Git and BigQuery review history stay permanently preserved.

4. **CLI Helper for GitHub-Savvy Users:** A lightweight CLI (`python -m sciaigov.cli ...`) streamlines creating `asset/...` branches, switching target channels, and opening scoped `COMMUNITY -> PUBLIC` promotion PRs, while standard `git` + GitHub Web workflows work directly out of the box.

### 8.3 BigQuery Data Model & OLTP Mitigation Strategy

BigQuery is the **sole authoritative metadata and governance store** (single dataset, e.g., `sciaigov`).

| Table | Pattern & Clustering | Key Columns |
| :--- | :--- | :--- |
| `users` | Append-versioned (+ `v_users`) · Clustered by `user_id, github_user_id` | `user_id`, `email`, `display_name`, `orcid`, `github_user_id`, `github_username`, `is_platform_admin`, `status`, `created_at`, `updated_at` |
| `communities` | Append-versioned (+ `v_communities`) · Clustered by `community_id, slug` | `community_id`, `slug`, `name`, `description`, `github_org`, `github_repo_name`, `github_repo_id`, `repo_visibility`, `branding_json`, `status`, `created_by`, `created_at`, `updated_at` |
| `role_assignments_events` | **Append-only Event Log** (+ `v_active_role_assignments`) · Clustered by `community_id, user_id` | `event_id`, `user_id`, `community_id`, `role`, `action` (`GRANT`\|`REVOKE`), `granted_by`, `reason`, `effective_at` |
| `policy_rules_versions` | **Append-only Versioned** (+ `v_active_policies`) · Clustered by `scope, community_id, asset_kind` | `policy_version_id`, `scope` (`GLOBAL`\|`COMMUNITY`), `community_id`, `asset_kind`, `source_maturity`, `target_maturity`, `rules_json` (`min_peer_approvals`, `allow_fast_track`, `required_checks`, `gates`), `updated_by`, `effective_at` |
| `api_tokens` | Append-versioned (+ `v_active_api_tokens`) · Clustered by `token_hash, community_id` | `token_id`, `owner_user_id`, `community_id`, `token_hash`, `scopes_json`, `expires_at`, `revoked_at`, `created_at` |
| `review_attestations` | **Append-only Permanent Ledger** · Partitioned by `DATE(created_at)` · Clustered by `community_id, asset_id, pr_number` | `attestation_id`, `pr_number`, `pr_url`, `github_repo_id`, `head_sha`, `community_id`, `asset_kind`, `asset_id`, `version`, `source_maturity`, `target_maturity`, `reviewer_user_id`, `reviewer_github_id`, `reviewer_orcid`, `source` (`UI`\|`GITHUB`), `decision` (`APPROVE`\|`REQUEST_CHANGES`\|`COMMENT`), `checklist_json`, `comment`, `inline_comments_json`, `created_at` |
| `catalog_assets` | **Append-versioned Projection** (+ `v_catalog_assets`) · Clustered by `community_id, kind, maturity, asset_id` | `community_id`, `kind`, `asset_id`, `maturity`, `version`, `branch_name`, `commit_sha`, `git_tag`, `pr_number`, `pr_url`, `revocation_mode`, `title`, `summary`, `license`, `tags`, `authors_json`, `dependencies_json`, `manifest_json`, `is_active`, `updated_at` |
| `audit_log` | **Append-only Immutable** · Partitioned by `DATE(timestamp)` · Clustered by `community_id, action` | `event_id`, `timestamp`, `actor_user_id`, `actor_source`, `action`, `community_id`, `target_ref`, `details_json`, `correlation_id` |
| `usage_telemetry` | **Append-only** · Partitioned by `DATE(timestamp)` · Clustered by `community_id, kind, asset_id` | `timestamp`, `community_id`, `kind`, `asset_id`, `ref_requested`, `resolved_version`, `client_agent`, `http_status`, `latency_ms` |
| `schema_migrations` | **Append-only DDL Tracker** | `migration_id`, `checksum`, `applied_by`, `applied_at`, `description` |

**Keeping BigQuery Fast & Contention-Free:**
1. **Append-Only Inserts + Latest-Row Views:** Every write appends an immutable row (via BigQuery Storage Write API / parameterized `INSERT`) and reads query `QUALIFY ROW_NUMBER() OVER (PARTITION BY ... ORDER BY updated_at DESC) = 1` views — completely avoiding streaming-buffer `UPDATE`/`DELETE` lockouts and DML concurrency caps.
2. **In-Memory TTL Cache:** Cloud Run caches active RBAC roles, community repo mappings, effective policies, and hot catalog views in-memory (30–60s TTL, evicted immediately on local writes/webhooks) so UI navigation and agent reads feel instant.
3. **Clean `MetadataStore` Protocol:** All BigQuery calls live behind a typed Python interface so local unit tests run against an in-memory implementation in milliseconds.

### 8.4 Workflow Parity: GitHub-Native vs. Platform UI

| User Action | GitHub-Native Path (in `sciaigov-<community>`) | Platform UI Path | Shared Mechanism |
| :--- | :--- | :--- | :--- |
| Author / edit asset (`UNDER_DEVELOPMENT`) | Create & push to `asset/<kind>/<id>/v<ver>` | Visual form + Monaco editor -> Save | Commits to `assets/<kind>/<id>/` on ephemeral asset branch via GitHub App |
| Submit draft (`DRAFT`) | Open **GitHub Draft PR** targeting `community` or `public` | Click "Submit Draft" | Opens Draft PR (`status:draft`) and triggers automated `DRAFT` checks |
| Request review (`UNDER_REVIEW`) | Click **"Ready for Review"** on the PR | Click "Request Review" | Converts Draft PR -> Ready PR (`status:under-review`); `sciaigov/policy-gate` runs full guardrails |
| Request changes (`UNDER_REVIEW -> DRAFT`) | Submit `Request changes` review & convert PR to Draft | Click "Request Changes" in Workbench | Preserves entire PR review thread; records review permanently in BigQuery |
| Peer review & approval | Submit GitHub PR Review (`Approve` / inline comments) | Review diff + checklist in Workbench -> Approve | Policy Gate aggregates verified GitHub reviews + UI attestations (deduplicated by `user_id`, SoD enforced, per-step quorum checked) and persists all reviews permanently in BigQuery |
| Complete promotion (`COMMUNITY` / `PUBLIC`) | Merge PR into `community` or `public` (unlocked when Policy Gate green) | Click "Complete Promotion" (enabled when Policy Gate green) | GitHub merges PR, deletes ephemeral branch (retaining PR forever), webhook creates annotated tag with review trailers & updates BigQuery |
| Promote `COMMUNITY -> PUBLIC` | `sciaigov promote` CLI or scoped PR off `public` | Click "Promote to PUBLIC" | Opens single-asset PR off `public`; on merge, tags release and cleans up superseded copy on `community` |
| Deprecate / Retire | PR updating `asset.yaml` in place (`DEPRECATED`) or removing dir (`RETIRED`) | Click "Deprecate" / "Retire" with reason | Merges PR on `community`/`public`, creates immutable deprecation/retirement tag & BigQuery tombstone |

---

## 9. Simplified GCP Serverless Deployment Architecture

The deployment architecture is intentionally minimized to **the smallest possible GCP footprint** that satisfies every requirement cleanly: **one environment**, **one Cloud Run service**, **one Artifact Registry repo**, **one runtime Service Account**, **one BigQuery dataset**, and **Secret Manager** — with **zero** Load Balancers, custom DNS, `fdl.ai` SSL certificates, Cloud CDN, Cloud Armor, VPC Connectors, Pub/Sub topics, Cloud Scheduler crons, GCS buckets, or Terraform state files.

### 9.1 System & Deployment Topology

```mermaid
flowchart TB
    subgraph Clients["Users, Agents & Developers"]
        WebUI["Scientists & Admins (Web Browser)"]
        Agents["AI Agents & Coding Assistants (MCP / Skills / Docker)"]
        GitUsers["GitHub-Savvy Developers (Git / GitHub Web / CLI)"]
    end

    subgraph GCP["Single GCP Project (Serverless — $0 Idle Cost)"]
        AR["Artifact Registry (sciaigov container image)"]
        SM["Secret Manager (GitHub App Key, Client & Webhook Secrets)"]

        subgraph CR["Single Cloud Run Service: sciaigov (Auto HTTPS *.run.app)"]
            SPA["Static FDL.ai Modern Web SPA (/* & /_app/*)"]
            API["FastAPI Core API, MCP v0.1 & Artifact Gateway (/api/*, /assets/*)"]
            GitOps["GitHub Webhook Receiver & Policy Gate (/webhooks/github)"]
            Val["In-Process Validators (Schema, AgentSkills, Dockerfile, Secret & MCP Probes)"]
            Cache["In-Memory LRU/TTL Cache (sciaigov.cache)"]
        end

        BQ[("Google BigQuery — Dataset: sciaigov (Sole Metadata, RBAC, Policy, Catalog & Audit Store)")]
        OptCB["Optional Cloud Build (Toggleable Sandbox Dockerfile Build + Trivy Scan)"]
    end

    subgraph GitHub["Per-Community GitHub Repositories"]
        GH1[("sciaigov-helio-physics (community, public + Ephemeral Asset PRs)")]
        GH2[("sciaigov-lunar-mission-planning (community, public + Ephemeral Asset PRs)")]
        GHN[("sciaigov-<future-community>")]
    end

    WebUI -- "HTTPS" --> SPA
    WebUI -- "HTTPS" --> API
    Agents -- "HTTPS" --> API
    GitUsers --> GH1
    GitUsers --> GH2

    GH1 -- "HTTPS Webhooks" --> GitOps
    GH2 -- "HTTPS Webhooks" --> GitOps
    GHN -- "HTTPS Webhooks" --> GitOps

    API --> Cache
    API --> BQ
    API --> GH1
    API --> GH2
    API --> GHN
    GitOps --> Val
    GitOps --> BQ
    GitOps --> Cache
    GitOps --> GH1
    GitOps --> GH2
    Val -. "optional (off by default)" .-> OptCB

    CR --> SM
    AR -. "image" .-> CR
```

### 9.2 Complete GCP Resource Inventory (Only 5 Core Resources!)

| # | GCP Resource | Name / Identifier | Configuration & Purpose | Idle Cost |
| :-: | :--- | :--- | :--- | :---: |
| 1 | **Cloud Run Service** | `sciaigov` | Single Python 3.12-slim container (FastAPI + zero-dependency Modern ESM/CSS FDL.ai SPA served from `/_app`, zero Node build stage). `2 vCPU`, `1 GiB RAM`, `concurrency: 80`, `min_instances: 0`, `max_instances: 5`, `--allow-unauthenticated` (app enforces auth on protected routes; public portal & `PUBLIC` agent URLs stay open). Uses Cloud Run's automatic `https://sciaigov-<hash>-<region>.a.run.app` TLS 1.3 URL — zero DNS/SSL setup! | **$0** |
| 2 | **Artifact Registry** | `sciaigov` (Docker repo) | Stores container images built via `gcloud builds submit` (no local Docker daemon required!) with cleanup policy keeping last 5 tagged revisions. | ~$0 |
| 3 | **BigQuery Dataset** | `sciaigov` | Holds the 10 governance/catalog tables and latest-row SQL views (`v_users`, `v_communities`, `v_active_role_assignments`, `v_active_policies`, `v_catalog_assets`, `v_active_api_tokens`). | **$0** (free tier 10 GiB storage / 1 TiB queries/mo) |
| 4 | **Secret Manager** | `sciaigov-github-app-private-key`, `sciaigov-github-app-client-secret`, `sciaigov-github-webhook-secret`, `sciaigov-session-secret` | Mounted as environment variables/files into Cloud Run at startup via least-privilege IAM. Zero secrets committed to Git or `config.yaml`. | <$0.25/mo |
| 5 | **Service Account** | `sa-sciaigov@<project>.iam.gserviceaccount.com` | Single runtime identity attached to Cloud Run with minimal scoped permissions (`bigquery.dataEditor` on dataset `sciaigov`, `bigquery.jobUser` on project, `secretmanager.secretAccessor` on the 4 secrets; plus `cloudbuild.builds.editor` only if optional sandbox builds are enabled). | **$0** |

### 9.3 Unified Container & Internal Module Architecture

Even though everything deploys in **one** Cloud Run container for simplicity and speed, the codebase maintains strict internal module boundaries so any layer can later be extracted into its own microservice without refactoring business logic:

```text
sciaigov/                     # Python 3.12+ package
├── main.py                   # FastAPI app mounting API, Artifact Gateway, Webhooks, and static SPA
├── config.py                 # Typed Pydantic config loader for config.yaml + env/secrets
├── state.py                  # Shared AppState container & cache invalidation
├── cache.py                  # Zero-dependency thread-safe LRU/TTL cache
├── cli.py                    # Developer CLI (local asset guardrail validation)
├── models/                   # Domain models (asset.yaml, server.json, SKILL.md, sandbox.yaml, RBAC, policy, reviews)
├── auth/                     # GitHub OAuth, PAT verification, RBAC guards, optional dev_persona_switcher
├── api/                      # REST endpoints (communities, RBAC, per-step policies, authoring, reviews, MCP v0.1)
├── gateway/                  # /assets/{community}/{kind}/{id}@{ref}/... resolver + in-memory cache
├── gitops/                   # GitHub App client, MockGitHub client, Option B1 lifecycle, webhook handler, Policy Gate
├── validators/               # Pluggable validators (envelope, MCP + SSRF, agentskills, Dockerfile, secrets, prompt safety)
├── store/                    # MetadataStore protocol + BigQuery impl (+ DDL migrations) + InMemory demo/test store
└── ops/                      # 3-branch IAM preflight, deploy, update, undeploy, rollback, verify-health CLI

web/                          # Zero-dependency Modern Web Standards SPA (FDL.ai design system)
├── index.html                # Semantic HTML5 shell + native <dialog closedby="any"> modals
└── _app/                     # Served on /_app/* (zero collision with /assets/{community}/...)
    ├── fdl-logo.webp         # Official FDL.ai header logo (auto-inverted for light mode)
    ├── styles.css            # Modern CSS (@layer, light-dark(), color-scheme, container queries)
    ├── dom.js                # XSS-safe DOM builders, clipboard & dialog fallbacks
    ├── api.js                # Backend REST client
    ├── templates.js          # Guided asset templates & AI agent snippet generators
    └── app.js                # All 5 interactive Mission Control workspaces
```

**FastAPI Route Table (Single Origin — Zero CORS Complexity):**
- `GET /healthz`, `GET /readyz` — Cloud Run liveness & readiness probes (verifies BigQuery & GitHub App key readiness).
- `GET /api/auth/*` — GitHub OAuth login/callback, session cookie, optional dev persona switch, PAT management.
- `GET/POST/PUT /api/v1/*` — Portal API (communities, members, RBAC, per-step policies, assets, PR workbench, audit logs).
- `GET /api/mcp/v0.1/*` — Official MCP Registry `v0.1` compatible REST endpoints.
- `GET /assets/{community}/{kind}/{asset_id}@{ref}/*` — Agent-first Artifact Delivery Gateway.
- `POST /webhooks/github` — HMAC-SHA256 verified GitHub webhook endpoint; acknowledges immediately (`202 Accepted`) and executes Policy Gate evaluation, tagging, and BigQuery catalog projection in FastAPI `BackgroundTasks` (with Cloud Run `--no-cpu-throttling` or synchronous fast path `< 5s` so background work always finishes cleanly!).
- `GET /*` — Serves the compiled FDL.ai React SPA (`index.html` fallback for client-side routes).

> [!NOTE]
> **Cloud Run Background Work Safety:** Because Cloud Run throttles CPU after an HTTP response finishes unless CPU is always allocated, the webhook handler runs fast validation & Policy Gate checks synchronously within the request (target `< 3s`, well inside GitHub's 10s webhook timeout) and only sets `--no-cpu-throttling` if optional async jobs are enabled. This avoids dropped background tasks without needing Pub/Sub!

### 9.4 Local Development & Fast Iteration Loop

Engineers can iterate locally in seconds before ever deploying to Cloud Run:
- **Local Mode (`./scripts/run-local.sh`):** Runs FastAPI (`uvicorn --reload`) + Vite dev server (`npm run dev`) locally against either:
  - an **in-memory fake store + local mock GitHub** (zero GCP/GitHub credentials needed for UI & workflow testing!), OR
  - live BigQuery + real test GitHub repos (using `gcloud auth application-default login` + optional `smee.io` / `ngrok` webhook forwarder).
- **Cloud Iteration (`./scripts/update.sh`):** Rebuilds and rolls out a new Cloud Run revision in ~60–90 seconds via `gcloud builds submit` + `gcloud run deploy`.

### 9.5 Authentication & Webhook Bootstrapping Simplicity

Because Cloud Run's HTTPS URL (`https://sciaigov-<hash>-<region>.a.run.app`) is assigned on first deployment:
1. `./scripts/deploy.sh` deploys the Cloud Run service and outputs the exact assigned HTTPS URL.
2. On first run (or if the URL changed), `./scripts/deploy.sh` prints the exact 2 fields to paste into your GitHub App settings (Webhook URL: `<cloud-run-url>/webhooks/github`, OAuth Callback URL: `<cloud-run-url>/api/auth/github/callback`) — or automatically updates the GitHub App webhook URL via the GitHub App API if permitted!

### 9.6 Future Production Scale-Out Path (Deferred Until Needed)

When moving beyond prototyping into broad public multi-organization operation, the clean modular boundaries allow incremental hardening without rewriting application code:
- Attach a custom domain (e.g., `gov.fdl.ai`) via Cloud Run domain mapping or Global HTTPS Load Balancer + Cloud CDN + Cloud Armor WAF.
- Split `gitops/` and `validators/` into separate Cloud Run services/jobs connected via Pub/Sub + Cloud Build + VPC egress filtering.
- Add GCP Identity Platform (Google Sign-In + ORCID OIDC) behind the existing `AuthProvider` interface and introduce separate `staging`/`prod` GCP projects.

---

## 10. Platform Operations & Maintenance Scripts

The repository MUST include a clean, idempotent operational CLI (`python -m sciaigov.ops`) exposed via thin POSIX shell wrappers under `scripts/`, driven by a **single `config.yaml`** file with zero Terraform boilerplate and intelligent IAM pre-flight handling.

### 10.1 Script Directory Layout

```text
config.yaml                   # Single declarative configuration file for the platform instance
scripts/
├── deploy.sh                 # Full end-to-end platform bootstrap & deployment
├── update.sh                 # Fast rolling update (code, schema, and/or policies)
├── undeploy.sh               # Guarded full platform teardown
├── rollback.sh               # Instant zero-build Cloud Run revision revert
├── community-provision.sh    # Provision or reconcile a community (BigQuery + GitHub repo)
├── verify-health.sh          # End-to-end synthetic smoke test suite
├── sync-catalog.sh           # Rebuild BigQuery catalog projection from authoritative GitHub repos
└── run-local.sh              # Local dev loop (FastAPI + Vite, optional in-memory mock mode)
```

All operational scripts accept `--config <path>` (default `./config.yaml`), `--dry-run`, and `--verbose`, fail fast (`set -euo pipefail`), are fully **idempotent**, and never echo secrets.

### 10.2 Mandatory IAM & Permissions Pre-Flight Check Protocol

**Every** cloud-mutating script (`deploy.sh`, `update.sh`, `undeploy.sh`, `rollback.sh`, `community-provision.sh`) MUST execute the **IAM Pre-Flight Checker** (`sciaigov.ops.preflight`) **before** touching any GCP or GitHub resource:

#### Step 1: Identify Active Principal & Operation Permission Set
- Reads `gcp.project_id` from `config.yaml` and active principal via `gcloud config get-value account` (supporting both user accounts and impersonated service accounts).
- Selects the exact minimal required GCP IAM permissions for the requested command:

| Operation | Required Effective GCP Permissions Checked via `projects.testIamPermissions` | Minimal Standard GCP Roles Covering Them |
| :--- | :--- | :--- |
| **`deploy.sh`** | `serviceusage.services.enable`, `serviceusage.services.get`, `artifactregistry.repositories.create`, `artifactregistry.repositories.uploadArtifacts`, `cloudbuild.builds.create`, `run.services.create`, `run.services.update`, `run.services.setIamPolicy`, `bigquery.datasets.create`, `bigquery.tables.create`, `bigquery.tables.updateData`, `bigquery.jobs.create`, `secretmanager.secrets.create`, `secretmanager.versions.add`, `secretmanager.secrets.setIamPolicy`, `iam.serviceAccounts.create`, `iam.serviceAccounts.actAs`, `resourcemanager.projects.setIamPolicy` | `roles/serviceusage.serviceUsageAdmin`, `roles/artifactregistry.admin`, `roles/cloudbuild.builds.editor`, `roles/run.admin`, `roles/bigquery.admin`, `roles/secretmanager.admin`, `roles/iam.serviceAccountAdmin`, `roles/iam.serviceAccountUser`, `roles/resourcemanager.projectIamAdmin` *(note: `roles/owner` satisfies all)* |
| **`update.sh`** (app + schema) | `cloudbuild.builds.create`, `artifactregistry.repositories.uploadArtifacts`, `run.services.update`, `run.services.get`, `bigquery.tables.create`, `bigquery.tables.updateData`, `bigquery.jobs.create` | `roles/cloudbuild.builds.editor`, `roles/artifactregistry.writer`, `roles/run.admin`, `roles/bigquery.dataEditor`, `roles/bigquery.jobUser` |
| **`undeploy.sh`** (default / `--purge-all`) | `run.services.delete`, `run.services.get` (+ if `--purge-all`: `bigquery.datasets.delete`, `artifactregistry.repositories.delete`, `secretmanager.secrets.delete`, `iam.serviceAccounts.delete`) | `roles/run.admin` (+ `roles/bigquery.admin`, `roles/artifactregistry.admin`, `roles/secretmanager.admin`, `roles/iam.serviceAccountAdmin` for `--purge-all`) |

#### Step 2: Evaluate Effective Permissions & Execute 3-Branch Resolution

The checker calls GCP's authoritative **`projects.testIamPermissions`** API (correctly accounting for inherited org/folder roles, Google Groups, and custom roles):

- **Branch A — All Required Permissions Present:**
  Logs a concise green verification table and proceeds directly to execution.
- **Branch B — Missing Permissions, AND Principal CAN Modify Project IAM (`resourcemanager.projects.setIamPolicy` is granted):**
  1. Clearly lists every missing permission and maps it to the minimal standard GCP role(s) required.
  2. Displays the exact `gcloud projects add-iam-policy-binding` command(s) it proposes to run.
  3. **Explicitly asks the user for interactive confirmation (`[y/N]`) before changing any IAM bindings** (never mutates IAM silently!).
  4. If the user confirms: applies the minimal role bindings, polls `projects.testIamPermissions` (up to 60s with backoff for IAM propagation), and continues seamlessly.
  5. If the user declines: exits cleanly with non-zero status and prints the exact commands for manual execution later.
- **Branch C — Missing Permissions, AND Principal CANNOT Modify Project IAM (`resourcemanager.projects.setIamPolicy` is NOT granted):**
  1. Clearly informs the user which permissions are missing and that their account (`<active_account>`) does not have permission (`resourcemanager.projects.setIamPolicy`) to grant those roles on project `<project_id>`.
  2. **Automatically generates and prints a ready-to-send email message** addressed to the user's GCP administrator containing the exact account, project ID, operation, missing permissions, requested minimal roles, rationale, and copy-pasteable `gcloud` commands for the admin:

```text
--------------------------------------------------------------------------------
SUGGESTED EMAIL TO YOUR GCP ADMINISTRATOR
--------------------------------------------------------------------------------
Subject: IAM Access Request for SciAIGov Platform on GCP Project "<project_id>"

Hi <Admin Name>,

I am deploying/managing the SciAIGov platform (serverless Cloud Run + BigQuery)
in GCP project "<project_id>" under account "<user_email>".

My account is currently missing the following GCP IAM permissions required to
run "<operation>" (and cannot self-grant IAM roles on this project):

Missing permissions:
  - <permission_1>
  - <permission_2>
  ...

Could you please grant the following minimal role(s) to <principal_type>:<user_email>
on project "<project_id>"?

Requested roles & rationale:
  - <role_1>: <concise justification, e.g., deploy/update Cloud Run service>
  - <role_2>: <concise justification, e.g., create BigQuery dataset & tables>
  ...

For convenience, here are the exact gcloud commands to grant these roles:

  gcloud projects add-iam-policy-binding <project_id> \
    --member="<principal_type>:<user_email>" \
    --role="<role_1>"
  ...

Thank you!
--------------------------------------------------------------------------------
```

  3. Exits non-zero cleanly without modifying any GCP resources.

#### Step 3: GitHub Pre-Flight Check
- For operations touching GitHub (`deploy.sh`, `community-provision.sh`, `update.sh --component policies`), verifies GitHub App authentication and checks that the App installation has access to the configured `github.organization` (or user account) with `contents: write`, `pull_requests: write`, `checks: write`, and `administration: write` (for repo creation & branch protection). If missing, prints the exact missing GitHub App permission(s) and a matching short request message for the GitHub organization admin.

### 10.3 Full Platform Deployment (`./scripts/deploy.sh`)

Takes an empty GCP project + configured `config.yaml` + GitHub App to a live, verified deployment in one command:

```bash
./scripts/deploy.sh [--config config.yaml] [--dry-run] [--skip-github-provision]
```

**Ordered Execution Stages (6 Fast Steps):**
1. **Pre-Flight Check:** Validates CLI tools (`gcloud`, `python3`/`uv`), `config.yaml` schema, GCP IAM permissions (3-branch protocol above), and GitHub App access.
2. **GCP Resource Bootstrap (Idempotent):**
   - Enables required GCP APIs (`run`, `bigquery`, `artifactregistry`, `cloudbuild`, `secretmanager`, `iam`, `cloudresourcemanager`).
   - Creates Artifact Registry repository (`sciaigov`), BigQuery dataset (`sciaigov`), and runtime Service Account (`sa-sciaigov`) with minimal dataset/secret IAM bindings.
   - Verifies required Secret Manager secrets exist (in interactive mode, prompts cleanly to create any missing secrets from stdin/PEM file without leaving files on disk).
3. **Remote Container Build & Push:** Runs `gcloud builds submit` to build the unified multi-stage `Dockerfile` (compiling React SPA + installing Python dependencies + `hadolint`) and push the immutable image tagged with Git SHA directly into Artifact Registry — **no local Docker daemon required**.
4. **Cloud Run Service Deployment:** Deploys `sciaigov` to Cloud Run attached to `sa-sciaigov`, mounting Secret Manager secrets and `config.yaml` settings, and captures the live `https://sciaigov-....a.run.app` URL.
5. **BigQuery Schema Migration & Initial Seeding:** Applies idempotent versioned DDL migrations (tracked in `schema_migrations`), seeds the **Platform Floor** policy, registers the bootstrap `PLATFORM_ADMIN` user, and seeds **`helio-physics`** and **`lunar-mission-planning`** with default quorum **`3`** across all review workflow steps.
6. **Per-Community GitHub Repo Provisioning & Health Verification:**
   - Runs `community-provision.sh` for `helio-physics` and `lunar-mission-planning` (creating `<github_org>/sciaigov-helio-physics` and `<github_org>/sciaigov-lunar-mission-planning` if absent, initializing the two protected curated branches `community` and `public` requiring PRs + `sciaigov/policy-gate`, enabling auto-delete of merged ephemeral branches, and writing `.sciaigov/platform-policy.yaml` + `.sciaigov/community-policy.yaml`).
   - Runs `verify-health.sh` against the live Cloud Run URL, records a `PLATFORM_DEPLOYED` event in BigQuery `audit_log`, and prints the live Portal URL, MCP Registry URL, and GitHub App Webhook/Callback URLs.

### 10.4 Fast Update & Upgrade (`./scripts/update.sh`)

Iterates on code, schemas, or policies with minimal friction and automatic rollback on bad deploys:

```bash
./scripts/update.sh [--component all|app|schema|policies] [--dry-run]
```

**Ordered Execution Stages:**
1. **Pre-Flight Check:** Verifies update-level IAM permissions (3-branch protocol) and summarizes what will change (Git SHA diff, pending BigQuery migrations).
2. **Expand-and-Contract BigQuery Migrations (`schema|all`):** Applies additive DDL changes and view updates before rolling the container.
3. **Build & Verified Revision Rollout (`app|all`):** Builds updated unified image via `gcloud builds submit`, deploys a new Cloud Run revision with `--no-traffic --tag=candidate`, runs `verify-health.sh` against the candidate URL, shifts 100% traffic on pass — or automatically keeps traffic on the previous healthy revision and exits non-zero on failure.
4. **Policy Mirror Sync (`policies|all`):** Updates `.sciaigov/platform-policy.yaml` across managed community GitHub repositories and writes a `PLATFORM_UPDATED` entry to BigQuery `audit_log`.

### 10.5 Guarded Full Platform Undeploy (`./scripts/undeploy.sh`)

Cleanly tears down the platform with safe defaults and explicit options for full cleanup:

```bash
./scripts/undeploy.sh [--purge-all] [--archive-github-repos] [--export-dir ./backup] [--dry-run]
```

**Safety Gates & Teardown Modes:**
1. **Pre-Flight & Explicit Confirmation:** Runs IAM pre-flight check and requires interactive confirmation typing the GCP `project_id` verbatim.
2. **Default Safe Teardown (Compute Cleanup):**
   - Detaches platform webhook URLs from managed community GitHub repositories (leaving repos, branches, tags, and assets completely untouched).
   - Deletes the Cloud Run service `sciaigov`.
   - **Retains** the BigQuery dataset (`sciaigov`) and Secret Manager secrets by default so you can redeploy later without losing governance data or re-entering secrets.
3. **Full GCP Cleanup (`--purge-all`):**
   - Optionally exports BigQuery governance tables (`users`, `communities`, `role_assignments_events`, `policy_rules_versions`, `review_attestations`, `audit_log`) locally to `--export-dir` (JSONL) before deletion.
   - Deletes the Cloud Run service, BigQuery dataset (`sciaigov`), Artifact Registry repository (`sciaigov`), Secret Manager secrets, and runtime Service Account (`sa-sciaigov`).
4. **GitHub Archival (`--archive-github-repos`):**
   - Marks managed community GitHub repositories read-only/archived via GitHub API rather than hard-deleting scientific history.
5. **Zero-Orphan Verification:** Queries Cloud Run and Artifact Registry to confirm zero leftover billable resources remain and prints a teardown summary.

### 10.6 Companion Operational Scripts

| Script | Purpose |
| :--- | :--- |
| **`./scripts/rollback.sh [--revision <rev>]`** | Instant (<10s), zero-build Cloud Run traffic revert to the previous healthy revision + audit log entry. |
| **`./scripts/community-provision.sh --slug <slug> [--visibility private\|public] [--quorum 3]`** | Idempotently creates/reconciles a single community's BigQuery record, GitHub repo, protected `community` & `public` branches, branch protections, and policy mirrors. |
| **`./scripts/verify-health.sh [--url <url>]`** | Synthetic E2E verification checking `/healthz`, `/readyz`, BigQuery views, GitHub App auth, Official MCP `v0.1` endpoint, `agentskills.io` index endpoint, and UI availability. |
| **`./scripts/sync-catalog.sh [--community <slug>]`** | Scans `community` and `public` branches, active `asset/*` PR branches, and release/deprecation/retirement tags across managed community GitHub repos to reconcile BigQuery `catalog_assets`. |
| **`./scripts/run-local.sh [--mock]`** | Starts local FastAPI + Vite dev servers for instant iteration (`--mock` uses in-memory store & mock GitHub with zero cloud dependencies). |

### 10.7 Single-File Configuration Contract (`config.yaml`)

```yaml
gcp:
  project_id: my-sciaigov-project
  region: us-central1
  service_name: sciaigov
  artifact_registry_repo: sciaigov
  bigquery_dataset: sciaigov
  bigquery_location: US
  runtime_service_account: sa-sciaigov
  min_instances: 0
  max_instances: 5

github:
  organization: my-github-org # Or personal GitHub handle for solo testing
  repo_prefix: sciaigov-
  default_repo_visibility: private # private | public
  app_id: "123456"
  installation_id: "78901234"

auth:
  bootstrap_admin_github: your-github-handle
  dev_persona_switcher: true # Enables testing all 5 roles & 3-reviewer quorums solo; set false for shared use

validation:
  enable_sandbox_cloud_build: false # Set true to run full Cloud Build + Trivy scans on sandbox Dockerfiles

platform_policy_floor:
  allow_fast_track_public: true
  min_peer_approvals:
    UNDER_DEVELOPMENT->DRAFT: 0
    DRAFT->UNDER_REVIEW: 0
    UNDER_REVIEW->COMMUNITY: 1
    UNDER_REVIEW->PUBLIC: 2
    COMMUNITY->PUBLIC: 2
    DEPRECATED->COMMUNITY: 1
    DEPRECATED->PUBLIC: 2

initial_communities:
  - slug: helio-physics
    name: Heliophysics
    description: Solar physics, space weather, CME forecasting, and magnetosphere AI assets.
    accent_color: "#FFB020"
    default_review_quorums:
      UNDER_REVIEW->COMMUNITY: 3
      UNDER_REVIEW->PUBLIC: 3
      COMMUNITY->PUBLIC: 3
      DEPRECATED->COMMUNITY: 3
      DEPRECATED->PUBLIC: 3
  - slug: lunar-mission-planning
    name: Lunar Mission Planning
    description: Lunar PSR mapping, trajectory/traverse planning, and autonomous mission AI assets.
    accent_color: "#00D1FF"
    default_review_quorums:
      UNDER_REVIEW->COMMUNITY: 3
      UNDER_REVIEW->PUBLIC: 3
      COMMUNITY->PUBLIC: 3
      DEPRECATED->COMMUNITY: 3
      DEPRECATED->PUBLIC: 3
```

---

## 11. User Experience & FDL.ai Brand Design System

### 11.1 Visual Identity (`fdl.ai` Alignment)

The UI embodies Frontier Development Lab's **"Mission Control for Applied Scientific AI"** visual identity purely through CSS, typography, and design tokens — completely independent of `fdl.ai` domain or SSL infrastructure:

- **Frontend Stack:** Zero-dependency Modern Web Standards SPA (native ES2023 modules + Modern CSS `@layer` / `light-dark()` / `color-scheme` / container queries + native `<dialog closedby="any">` modals with light-dismiss fallback), served on `/_app/*` directly by FastAPI (zero `node_modules`, zero bundler step, single-stage Python container; decoupled JSON API allows upgrading to a React/Vite frontend later if desired).
- **Color Palette (Dark-First with Accessible Light Mode Toggle):**
  - *Deep Space Surfaces:* Primary canvas `#060913`, elevated panel `#0D1326`, subtle border `rgba(148, 163, 184, 0.16)`.
  - *Luminous Semantic Accents:* Electric Cyan `#00D1FF` (primary interactive / AI intelligence & `lunar-mission-planning`), Solar Amber `#FFB020` (`helio-physics` / `UNDER_REVIEW` & `DEPRECATED` signals), Earth Emerald `#10B981` (`PUBLIC` / passing guardrail checks), Nebula Violet `#8B5CF6` (`COMMUNITY` curated badge), Crimson `#EF4444` (failing checks / `RETIRED` / emergency revocation).
- **Typography:** Geometric sans-serif (`Space Grotesk` or `Inter`) for headings and clean scientific prose; `JetBrains Mono` for URLs, SemVer badges, Git SHAs, `SKILL.md` frontmatter, `server.json`, and `Dockerfile` views.
- **Modular Community Sub-Branding:** Each community (`helio-physics`, `lunar-mission-planning`, and future domains) displays its own emblem, accent stripe, and domain description inside the cohesive FDL.ai shell.
- **Accessibility:** WCAG 2.1 AA contrast compliance, full keyboard navigation, screen-reader landmarks.

### 11.2 Core UI Workspaces

1. **Unified & Per-Community Registry Explorer:** Faceted search by community, asset kind (MCP Server, Skill, Sandbox), maturity badge, tags, license, and domain taxonomy; instant preview cards showing version, health, and adoption counts.
2. **Asset Detail & "Use in AI Agent" Drawer:**
   - Displays rendered `README.md` / `SKILL.md`, interactive `server.json` tool/env-var tables, or syntax-highlighted `Dockerfile` + resource profile.
   - **One-Click Agent Integration:** Toggle between mutable channel URL (`@public`/`@community`) and pinned reproducible URL (`@vX.Y.Z`); copy ready-to-paste snippets for Claude Code, Gemini CLI, Cursor, VS Code `mcp.json`, Antigravity, or `docker build <url>`.
   - Full version history, provenance commit SHA, BibTeX citation copy button, and a permanent **"Peer Reviews & Provenance"** timeline rendered from BigQuery `review_attestations` (including reviewer identities, checklists, inline comments, and permanent links to merged GitHub PRs—retained forever even after ephemeral branch deletion and asset retirement).
3. **Guided Asset Authoring Studio:**
   - Step-by-step form wizards tailored per asset kind (auto-generating valid `asset.yaml` + `server.json` / `SKILL.md` / `Dockerfile` + `sandbox.yaml`) paired with a live Monaco code editor, file uploader for skill `scripts/`/`references/`, and instant client-side schema validation.
4. **Promotion & Peer-Review Workbench:**
   - Visual lifecycle progress bar showing current state, next eligible states (including fast-track `UNDER_REVIEW -> PUBLIC`), and every required guardrail check with inline logs.
   - Side-by-side file diff against the target maturity branch, structured community review checklist, inline comments, per-step quorum progress tracker (e.g., `2 / 3 approvals`, combining GitHub + UI approvals), and deep link to the underlying PR in `sciaigov-<community>`.
5. **Community & Platform Governance Consoles:**
   - Member directory & role manager; **per-workflow-step quorum & guardrail editor** (visually showing locked Platform Floor bounds alongside customizable Community thresholds for each transition); BigQuery-powered Audit Log viewer and Asset Adoption Telemetry dashboard.
6. **Future Assets Tab (Right of Governance):**
   - Filterable catalog explaining all 10 planned future asset classes and platform capabilities (Agents, Agent Templates, Embeddings, Data Assets, Science Specs, Hosted MCP Servers, External Sandbox Orchestration, Pre/Post Hooks, Principled Guardrails such as `AGENTS.md`/`CLAUDE.md`, and HITL Workflow Gates) alongside the exact v1 architectural hook already provisioned for each.

---

## 12. Security, Threat Model & Compliance

1. **Supply-Chain & Malicious Asset Mitigation:**
   - Agent Skills (`SKILL.md` + `scripts/`) and MCP server descriptions are active prompt/execution surfaces. All `COMMUNITY` and `PUBLIC` promotions run automated secret scans, static script analysis, and prompt-injection/exfiltration heuristics, backed by mandatory human peer review with Separation of Duties.
   - Remote MCP probe validator enforces application-level DNS/IP resolution checks rejecting RFC1918, loopback, and GCP metadata (`169.254.169.254`) addresses before opening outbound HTTP connections (SSRF protection).
   - When optional `enable_sandbox_cloud_build` is enabled, untrusted Dockerfiles build exclusively inside ephemeral Cloud Build workers — never inside the live Cloud Run container.
2. **GitHub App & Per-Community Repo Isolation:**
   - All incoming webhooks verify HMAC-SHA256 (`X-Hub-Signature-256`) before processing.
   - Private community repos prevent leaking pre-publication `DRAFT`/`COMMUNITY` artifacts on GitHub while the Artifact Delivery Gateway exposes only `PUBLIC` assets unauthenticated.
3. **Data Isolation & Token Hygiene:**
   - Non-public community assets always emit `Cache-Control: private, no-store`.
   - API tokens are stored exclusively as HMAC-SHA256 hashes; secrets declared in MCP `server.json` (`isSecret: true`) are metadata descriptors only — SciAIGov **never** stores user runtime API keys in GitHub or BigQuery.
   - `auth.dev_persona_switcher` is restricted exclusively to authenticated `PLATFORM_ADMIN` sessions and displays an unmistakable warning banner when active.
4. **Emergency Incident Response:**
   - `COMMUNITY_ADMIN` and `PLATFORM_ADMIN` can invoke one-click Emergency Revocation (`-> RETIRED`, `hard_tombstone`) that immediately evicts in-memory caches, removes the asset from active branches, returns `410 Gone` with an advisory payload, and writes an immutable audit record.

---

## 13. Future Roadmap & Architectural Provisioning

The following future capabilities are explicitly provisioned for in the v1 architecture so they can be implemented incrementally without breaking changes:

| Future Feature | Provisioning Built Into v1 Today |
| :--- | :--- |
| **Agents** | Polymorphic `kind: agent` in `asset.yaml` + typed `dependencies[]` graph composing `mcp_server`, `skill`, `sandbox`, `guardrail`, and `hook` assets with SemVer constraints. |
| **Agent Templates** | Polymorphic `kind: agent_template` with parameterized manifest placeholders & scaffolding metadata under the same registry & lifecycle engine. |
| **Embeddings** | Polymorphic `kind: embedding` + `storage_refs[]` (`gcs://`, `hf://`, `doi:` + SHA-256 digests) so large vector artifacts stay out of Git while governance & provenance stay in GitHub/BigQuery. |
| **Data Assets** | Polymorphic `kind: data_asset` + `storage_refs[]` + scholarly `references.doi` / `license` / `dataClassification` metadata for dataset cards, Zarr/Parquet/NetCDF manifests, and access policies. |
| **Hosting MCP Servers** | `server.json` `_meta["ai.fdl.sciaigov"].deploymentMode` includes `platform_hosted`, and agents consume via stable platform `/assets/.../server.json` indirection — allowing seamless migration from external URLs to platform-managed Cloud Run/GKE MCP hosting. |
| **External Sandbox Orchestration (AWS, GCP, Slurm)** | `sandbox.yaml` already captures `resources` (CPU/RAM/GPU), `architectures`, `network_policy`, `prebuilt_image` OCI ref, and `hpc_compatibility` (Apptainer/Singularity/MPI hints) ready for future Cloud Batch, AWS Batch, and Slurm adapters. |
| **Pre/Post Hooks** | Two clean seams: (a) internal lifecycle event dispatcher in `gitops/` (easily upgraded to Pub/Sub CloudEvents later), and (b) runtime agent hooks as `kind: hook` assets attachable via `dependencies[]`. |
| **Principled Guardrails (`AGENTS.md`, `CLAUDE.md`, etc.)** | Polymorphic `kind: guardrail` assets + community-scoped instruction URLs (`/assets/{community}/guardrail/...`) attachable as community defaults or referenced in agent/skill `dependencies[]`. |
| **Workflow Gates & Humans-in-the-Loop (HITL)** | Policy rules model approval stages per workflow step as an extensible ordered list of typed **Gates** (`automated_check`, `peer_review_quorum`, future `hitl_approval_gate`, `external_webhook_gate`), backed by the `review_attestations` audit schema. |
| **Science Specs (Spec-Driven Development)** | Polymorphic `kind: science_spec` (for algorithms, preprocessing toolsets, predictive models) leveraging `asset.yaml`'s scholarly provenance (`orcid`, `doi`, `citation_bibtex`), versioned Markdown specs, validation gates, and dependency linking to implementing sandboxes/skills. |

---

## 14. Non-Functional Requirements & Observability

- **Artifact Delivery Latency (Agent Consumption):** p95 `< 150 ms` for in-memory cached `PUBLIC` artifacts; p95 `< 800 ms` on cold GitHub fetch (excluding Cloud Run cold start when `min_instances: 0`).
- **UI API Latency:** p95 `< 500 ms` for cached catalog reads; p95 `< 2 s` for GitHub write mutations (PR creation/review submission).
- **Zero-Idle Cost:** With `min_instances: 0`, no Load Balancer, no VPC Connector, and BigQuery on-demand pricing, idle monthly GCP cost is effectively **$0** (under $1/mo for Secret Manager + tiny Artifact Registry storage).
- **Observability:** Structured JSON logs written to `stdout` (ingested automatically by GCP Cloud Logging with zero extra agent) correlated by `X-Correlation-ID`, plus built-in Cloud Run request/latency/error metrics in GCP Console.

---

## 15. Ratified Architectural Decisions

1. **Single-Environment, Minimal-Bureaucracy Prototype:** One GCP project, one `config.yaml`, one unified Cloud Run service (`sciaigov`) using Cloud Run's automatic HTTPS URL (zero `fdl.ai` DNS/SSL binding, zero Load Balancer/CDN/WAF/VPC/PubSub/Terraform overhead), with a clean modular scale-out path for later.
2. **BigQuery-Only Metadata Backend:** Google BigQuery (`sciaigov` dataset) is the sole authoritative administrative, RBAC, policy, catalog-index, and audit database using append-only tables, latest-row SQL views, and in-memory TTL caching behind a testable `MetadataStore` abstraction.
3. **Fast-Track `UNDER_REVIEW -> PUBLIC` Enabled:** Direct promotion from `UNDER_REVIEW` to `PUBLIC` is supported as a first-class workflow step subject to full `PUBLIC`-tier automated guardrails and the community's `UNDER_REVIEW -> PUBLIC` review quorum.
4. **Per-Community GitHub Repositories:** Each scientific community has its own dedicated GitHub repository (`<github_org>/sciaigov-<community_slug>`), managed by one SciAIGov GitHub App (which also handles GitHub OAuth sign-in).
5. **Application Stack:** Single-stage Python 3.12+ container bundling FastAPI + Pydantic v2 backend (with zero-dependency `TTLMemoryCache` and in-process validators) and a zero-dependency Modern Web Standards SPA (`web/_app/*`, FDL.ai visual branding) — eliminating `node_modules` and multi-stage Node builds for ultra-fast local & Cloud Run iteration.
6. **Initial Communities & Configurable Per-Step Quorums:** Launches with **`helio-physics`** and **`lunar-mission-planning`**, each seeded with a peer-review quorum of **`3`** across all review steps, configurable per workflow transition by `COMMUNITY_ADMIN`s above the non-bypassable Platform Floor.
7. **Self-Diagnosing IAM Pre-Flight Checks:** All deployment and maintenance scripts verify effective IAM permissions via `projects.testIamPermissions`, offer confirmed self-granting when the caller holds `resourcemanager.projects.setIamPolicy`, and otherwise generate a ready-to-send administrator email with exact missing permissions, minimal roles, and copy-pasteable `gcloud` commands.
8. **Concurrent GitOps Branching & 3-Layer Permanent Review Preservation:** Each community repo maintains exactly two long-lived protected branches (`community` and `public`, exclusive per version with `@community` transparently resolving `COMMUNITY` or `PUBLIC`), unlimited concurrent per-asset ephemeral branches (`asset/<kind>/<id>/v<ver>`) driven by GitHub's native Draft PR (`DRAFT`) and Ready PR (`UNDER_REVIEW`) lifecycle, in-place `asset.yaml` deprecation (`DEPRECATED`), and removal PR + immutable Git tag + BigQuery history (`RETIRED`). Every peer review is preserved permanently across three layers: retained GitHub PR archives, immutable BigQuery `review_attestations`, and annotated Git release tag provenance trailers.

---

## 16. Version & Change Log

| Version | Date | Author | Summary of Changes |
| :--- | :--- | :--- | :--- |
| **0.1.0** | 2026-12-01 | Project Owner | Initial functional, technical, and future-feature requirements draft. |
| **0.2.0** | 2026-12-01 | Antigravity (Review & Enrichment) | Structured full specification for reproducibility from scratch: added polymorphic `asset.yaml`, Official MCP Registry (`server.json` & `v0.1` API), `agentskills.io` progressive disclosure, `sandbox.yaml` + Dockerfile contract, 7-state lifecycle state machine, Single-Asset Scoped Promotion PRs, multi-community RBAC + SoD, monotonic two-tier Policy Guardrails, BigQuery append-only schema, agent-first URL contracts, FDL.ai visual design spec, security threat model, provisioning for all 10 future features, and changelog. |
| **0.3.0** | 2026-12-01 | Antigravity (Ratification & Deployment/Ops Expansion) | Incorporated ratified decisions: BigQuery-only metadata backend, fast-track `UNDER_REVIEW -> PUBLIC`, per-community GitHub repositories, React+Vite+Tailwind + Python FastAPI stack, initial communities `helio-physics` & `lunar-mission-planning` with configurable per-step quorum defaulting to `3`; expanded GCP deployment architecture and added platform maintenance scripts section. |
| **0.4.0** | 2026-12-01 | Antigravity (Lean Single-Env Simplification & IAM Pre-Flight) | Simplified deployment architecture dramatically for rapid testing and iteration with zero bureaucracy: collapsed to a single environment driven by one `config.yaml` and a single unified Cloud Run service (`sciaigov`) using Cloud Run's automatic HTTPS URL (removed multi-env `dev`/`staging`/`prod`, custom `fdl.ai` DNS/SSL certificates, Load Balancer, Cloud Armor, Cloud CDN, VPC Connector, Pub/Sub, Cloud Scheduler, GCS buckets, Terraform state, and Identity Platform setup); kept FDL.ai purely as visual UI branding; moved core validators in-process (making Cloud Build sandbox scanning optional/toggleable); reused the SciAIGov GitHub App for OAuth + added optional `dev_persona_switcher` for solo end-to-end RBAC/quorum testing; added remote builds via `gcloud builds submit` (no local Docker required) and `run-local.sh`; added the 3-branch IAM Pre-Flight Verification Protocol in Section 10.2 (`projects.testIamPermissions` check -> confirmed self-grant if `setIamPolicy` is available -> automatic administrator request email template with exact permissions, roles, and `gcloud` commands otherwise). |
| **0.5.0** | 2026-12-01 | Antigravity (Concurrent Per-Asset GitOps & Permanent Review Preservation) | Replaced the 7-singleton-branch Git model with a concurrency-safe GitOps topology: 2 long-lived protected branches (`community`, `public`) with exclusive per-version ownership (gateway resolves `@community` across `COMMUNITY` and `PUBLIC`); unlimited concurrent ephemeral per-asset branches (`asset/<kind>/<id>/v<ver>`) mapped to `UNDER_DEVELOPMENT` (no PR), `DRAFT` (GitHub Draft PR), and `UNDER_REVIEW` (Ready-for-Review PR) preserving review threads across rework loops; scoped single-asset PRs for `COMMUNITY -> PUBLIC` promotion; in-place `asset.yaml` update + tag for `DEPRECATED`; removal PR + immutable `retired/<kind>/<id>/v<ver>` tag + BigQuery history/tombstone for `RETIRED` (no extra long-lived branches); added 3-Layer Permanent Peer-Review Preservation (Section 4.4: retained GitHub PRs + immutable BigQuery `review_attestations` capturing full GitHub & UI reviews/inline comments + annotated Git release tag provenance trailers) and permanent UI review timelines. |
| **0.6.0** | 2026-12-01 | Antigravity (Initial Full Implementation & Spec Sync) | Implemented complete v1 platform across `sciaigov/`, `web/`, `scripts/`, `Dockerfile`, `config.yaml.example`, and 27 passing automated tests (`tests/`). Refined frontend to a zero-dependency Modern Web Standards SPA (`web/_app/*` using native ESM, Modern CSS `light-dark()` / `@layer` / container queries, and `<dialog closedby="any">` modals with light-dismiss fallback), eliminating `node_modules` and simplifying `Dockerfile` to a fast single-stage Python 3.12-slim image; replaced `cachetools` with a zero-dependency thread-safe `TTLMemoryCache` (`sciaigov/cache.py`); hardened `PolicyGateEngine.infer_pr_transition()` to derive transition state authoritatively from GitHub PR metadata (`draft`, `base_branch`, `head_branch`) rather than editable PR body trailers; added `README.md` quickstart and deployment guide. |
| **0.6.1** | 2026-12-01 | Antigravity (Official FDL.ai Logo Integration) | Bundled the official FDL.ai header logo (`web/_app/fdl-logo.webp`) directly into the Mission Control UI header with explicit aspect dimensions (`width`/`height`, `fetchpriority="high"`) and automatic `filter: invert(1)` light-mode contrast adaptation. |
| **0.6.2** | 2026-12-01 | Antigravity (Future Assets Roadmap Tab) | Added the **Future Assets** tab directly to the right of **Governance** in the UI (`web/index.html`, `web/_app/app.js`), presenting filterable cards explaining all 10 upcoming scientific AI asset types & capabilities alongside the v1 architectural hooks already provisioned for each. |
