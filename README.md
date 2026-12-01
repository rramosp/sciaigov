# SciAIGov — Scientific AI Asset Governance Portal & Registry

**SciAIGov** is a multi-community governance portal, curated registry, and GitOps platform for scientific AI assets — supporting **MCP Servers** (local & remote, Official MCP Registry `v0.1`), **Agent Skills** (`agentskills.io` standard with progressive disclosure), and **Execution Sandboxes** (`Dockerfile` + `sandbox.yaml`) across autonomous scientific communities (launching with **`helio-physics`** and **`lunar-mission-planning`**).

See [spec.md](spec.md) for the complete architectural specification and version changelog.

---

## 60-Second Local Quickstart (Zero Cloud Credentials Required)

Run the full FDL.ai-branded Mission Control UI, FastAPI backend, Official MCP `v0.1` Registry, Agent Artifact Gateway, and simulated multi-repo GitHub GitOps locally in memory:

```bash
./scripts/run-local.sh --mock
```

Open **http://127.0.0.1:8080** in your browser:
- Use the **Dev Persona Switcher** banner at the top to test all 5 RBAC roles (`Platform Admin`, `Community Admin`, `Developer Alice`, `Reviewer 1 Bob`, `Reviewer 2 Carol [UI-only]`, `Reviewer 3 Dave`, `Science User Eve`) and walk an asset end-to-end through a 3-reviewer quorum with Separation of Duties.
- Explore the live seeded registries for **`helio-physics`** and **`lunar-mission-planning`**, inspect the open fast-track `PUBLIC` PR in **Review Workbench**, and copy ready-to-paste AI agent URLs & snippets.
- Verify all endpoints automatically:
  ```bash
  ./scripts/verify-health.sh --url http://127.0.0.1:8080
  ```

---

## Agent-First Consumption URLs

| Asset Kind | Standard Endpoint |
| :--- | :--- |
| **Official MCP Registry `v0.1`** | `GET /api/mcp/v0.1/servers` · `GET /api/communities/{community}/mcp/v0.1/servers` |
| **MCP Manifest & Client Config** | `GET /assets/{community}/mcp_server/{id}@{ref}/server.json` · `.../client-config?client=claude\|cursor\|gemini\|vscode` |
| **Agent Skills Progressive Index** | `GET /assets/{community}/skill/index.json?maturity=public\|community` |
| **Agent Skill (`agentskills.io`)** | `GET /assets/{community}/skill/{id}@{ref}/SKILL.md` · `.../bundle.tar.gz` · `.../manifest.json` |
| **Execution Sandbox** | `GET /assets/{community}/sandbox/{id}@{ref}/Dockerfile` · `.../sandbox.yaml` · `.../context.tar.gz` |

`{ref}` accepts mutable channels (`@public`, `@community`, `@draft`, `@under-review`), immutable release tags (`@v1.0.0`), or exact Git commit SHAs. Non-public channels authenticate via `Authorization: Bearer sciaigov_...` (create tokens in **Governance → Agent API Tokens**).

---

## Single-Environment GCP Serverless Deployment

### 1. Configure `config.yaml`
```bash
cp config.yaml.example config.yaml
# Edit gcp.project_id, gcp.region, github.organization, github.app_id, github.client_id, github.installation_id
```

### 2. Create One GitHub App (Handles OAuth + Per-Community Repos + Policy Gate)
In GitHub Settings → Developer settings → GitHub Apps:
- **Repository permissions:** `Contents: Read & write`, `Pull requests: Read & write`, `Checks: Read & write`, `Administration: Read & write` (for repo & branch protection provisioning), `Metadata: Read-only`.
- **Subscribe to events:** `Pull request`, `Pull request review`, `Pull request review comment`.
- Install the App on your target organization (or personal testing account).

### 3. Deploy, Update & Undeploy (With Self-Diagnosing IAM Pre-Flight)

Every operational script verifies your GCP account's effective IAM permissions via `projects.testIamPermissions` before mutating anything. If permissions are missing:
- If you hold `resourcemanager.projects.setIamPolicy`, it lists the exact missing permissions, minimal roles, and `gcloud` commands and asks your confirmation (`[y/N]`) before granting them.
- Otherwise, it generates a **ready-to-send email message for your GCP administrator** with the exact permissions, roles, rationale, and copy-pasteable `gcloud` commands.

```bash
# Check IAM permissions standalone
python3 -m sciaigov.ops preflight --operation deploy

# Full deployment (GCP APIs, Artifact Registry, BigQuery DDL + seed, Secret Manager, Cloud Run, community repos)
./scripts/deploy.sh

# Fast rolling update (code, schema, and/or policy mirrors) with candidate verification
./scripts/update.sh --component all

# Instant zero-build Cloud Run traffic rollback
./scripts/rollback.sh

# Guarded teardown (default removes Cloud Run only, preserving BigQuery & GitHub repos)
./scripts/undeploy.sh
./scripts/undeploy.sh --purge-all --export-dir ./backup
```

After first `./scripts/deploy.sh`, copy the printed **Webhook URL** and **OAuth Callback URL** (`https://sciaigov-....a.run.app/...`) into your GitHub App settings.

---

## Developer CLI & Automated Tests

```bash
# Run full test suite (models, monotonic policies, validators, GitOps, API, Gateway, IAM preflight)
python3 -m pytest -v

# Validate a local asset directory against platform guardrails before opening a PR
python3 -m sciaigov.cli validate ./path/to/assets/skill/my-skill --target PUBLIC
```
