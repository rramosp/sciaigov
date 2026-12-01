/** SciAIGov FDL.ai Mission Control SPA — All 5 Governance Workspaces. */

import { api } from "./api.js";
import {
  clearAndAppend,
  copyToClipboard,
  el,
  installDialogLightDismissFallback,
  kindLabel,
  maturityBadge,
  showToast,
} from "./dom.js";
import { buildAgentSnippets, generateAssetTemplates } from "./templates.js";

const state = {
  tab: "registry",
  me: null,
  personas: [],
  communities: [],
  selectedCommunity: "", // "" = all communities
  kindFilter: "",
  maturityFilter: "",
  includeRetired: false,
  searchQuery: "",
  assets: [],
  openPRs: [],
  selectedPR: null,
  govCommunity: "helio-physics",
  govSubtab: "policies",
  futureCategory: "all",
  studio: {
    community: "helio-physics",
    kind: "skill",
    id: "solar-wind-anomaly",
    version: "1.0.0",
    title: "Solar Wind Anomaly Detector Skill",
    summary: "Detect L1 solar wind proton density and IMF Bz anomalies for geomagnetic alerts.",
    license: "Apache-2.0",
    targetChannel: "PUBLIC",
    files: null,
    activeFile: "SKILL.md",
    lastGateResult: null,
  },
};

function initTheme() {
  const saved = localStorage.getItem("sciaigov_theme") || "dark";
  document.documentElement.setAttribute("data-theme", saved);
  const btn = document.getElementById("theme-toggle");
  btn?.addEventListener("click", () => {
    const cur = document.documentElement.getAttribute("data-theme") || "dark";
    const next = cur === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", next);
    localStorage.setItem("sciaigov_theme", next);
  });
}

function getCommunityAccent(slug) {
  const c = state.communities.find((x) => x.slug === slug);
  return c?.branding?.accent_color || "#00D1FF";
}

function userHasRole(communitySlug, allowedRoles) {
  if (!state.me?.authenticated) return false;
  if (state.me.user?.is_platform_admin) return true;
  const roles = state.me.roles_by_community?.[communitySlug] || [];
  return roles.some((r) => allowedRoles.includes(r));
}

async function refreshCore() {
  const [me, communities] = await Promise.all([api.getMe(), api.listCommunities()]);
  state.me = me;
  state.communities = communities;
  if (communities.length > 0 && !communities.some((c) => c.slug === state.govCommunity)) {
    state.govCommunity = communities[0].slug;
    state.studio.community = communities[0].slug;
  }

  renderUserChip();
  await renderPersonaBanner();
  await refreshOpenPRCount();
}

function renderUserChip() {
  const chip = document.getElementById("user-chip");
  if (!chip) return;
  if (!state.me?.authenticated) {
    clearAndAppend(
      chip,
      el("span", { class: "muted" }, "Public Visitor"),
      state.me?.github_oauth_configured
        ? el("a", { href: "/api/auth/github/login", class: "btn btn-primary btn-sm" }, "Sign in with GitHub")
        : null
    );
    return;
  }
  const u = state.me.user;
  clearAndAppend(
    chip,
    el("span", { class: "dot", style: { background: u.is_platform_admin ? "#FFB020" : "#10B981" } }),
    el("strong", {}, u.display_name),
    u.is_platform_admin ? el("span", { class: "badge badge-under_review" }, "PLATFORM ADMIN") : null
  );
}

async function renderPersonaBanner() {
  const banner = document.getElementById("persona-banner");
  const select = document.getElementById("persona-select");
  const rolesEl = document.getElementById("persona-roles");
  if (!banner || !select) return;

  if (!state.me?.dev_persona_switcher) {
    banner.hidden = true;
    return;
  }
  try {
    state.personas = await api.listPersonas();
  } catch {
    banner.hidden = true;
    return;
  }
  banner.hidden = false;
  clearAndAppend(
    select,
    state.personas.map((p) =>
      el(
        "option",
        { value: p.user_id, selected: p.user_id === state.me?.user?.user_id },
        `${p.display_name}${p.github_username ? ` (@${p.github_username})` : " (UI-only)"}`
      )
    )
  );
  const rmap = state.me?.roles_by_community || {};
  const roleSummary = Object.entries(rmap)
    .map(([slug, rs]) => `${slug}: [${rs.join(", ")}]`)
    .join(" · ");
  rolesEl.textContent = roleSummary || (state.me?.user?.is_platform_admin ? "Global Platform Admin" : "No community roles");

  select.onchange = async () => {
    try {
      await api.switchPersona(select.value);
      showToast(`Switched active persona`);
      await refreshCore();
      await renderActiveTab();
    } catch (err) {
      showToast(err.message, "error");
    }
  };
}

async function refreshOpenPRCount() {
  const badge = document.getElementById("nav-pr-badge");
  if (!badge || !state.me?.authenticated) return;
  let total = 0;
  for (const comm of state.communities) {
    try {
      const prs = await api.listPRs(comm.slug, "open");
      total += prs.length;
    } catch {
      // ignore if user not member of community
    }
  }
  badge.textContent = String(total);
  badge.hidden = total === 0;
}

// ---------------------------------------------------------------------------
// Workspace 1: Registry Explorer
// ---------------------------------------------------------------------------

async function renderRegistry(root) {
  state.assets = await api.listAssets({
    community: state.selectedCommunity,
    kind: state.kindFilter,
    maturity: state.maturityFilter,
    search: state.searchQuery,
    include_retired: state.includeRetired ? "true" : "",
  });

  const statsRow = el(
    "div",
    { class: "grid-stats" },
    statCard("Communities", state.communities.length, "#00D1FF"),
    statCard("Visible Assets", state.assets.length, "#e6edf7"),
    statCard("Public Curated", state.assets.filter((a) => a.maturity === "PUBLIC").length, "#10B981"),
    statCard(
      "In Review / Draft",
      state.assets.filter((a) => ["UNDER_REVIEW", "DRAFT", "UNDER_DEVELOPMENT"].includes(a.maturity)).length,
      "#FFB020"
    )
  );

  // Community filter bar
  const commPills = el(
    "div",
    { class: "filter-bar" },
    el(
      "button",
      {
        class: `pill-btn ${state.selectedCommunity === "" ? "active" : ""}`,
        onClick: () => {
          state.selectedCommunity = "";
          renderActiveTab();
        },
      },
      "All Communities"
    ),
    ...state.communities.map((c) =>
      el(
        "button",
        {
          class: `pill-btn ${state.selectedCommunity === c.slug ? "active" : ""}`,
          onClick: () => {
            state.selectedCommunity = c.slug;
            renderActiveTab();
          },
        },
        el("span", { class: "dot", style: { background: c.branding?.accent_color || "#00D1FF" } }),
        `${c.name} (${c.slug})`
      )
    ),
    state.me?.user?.is_platform_admin
      ? el(
          "button",
          {
            class: "btn btn-sm btn-primary",
            style: { marginLeft: "auto" },
            onClick: () => openNewCommunityDialog(),
          },
          "+ New Community"
        )
      : null
  );

  // Kind + Maturity + Search filter bar
  const searchInput = el("input", {
    type: "search",
    class: "input",
    placeholder: "Search assets, tags, descriptions…",
    value: state.searchQuery,
    style: { flex: "1", minWidth: "220px" },
  });
  let searchTimer = null;
  searchInput.addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      state.searchQuery = searchInput.value;
      renderActiveTab();
    }, 220);
  });

  const kindSelect = el(
    "select",
    {
      class: "select",
      "aria-label": "Filter by asset kind",
      onChange: (e) => {
        state.kindFilter = e.target.value;
        renderActiveTab();
      },
    },
    el("option", { value: "", selected: state.kindFilter === "" }, "All Asset Kinds"),
    el("option", { value: "mcp_server", selected: state.kindFilter === "mcp_server" }, "MCP Servers"),
    el("option", { value: "skill", selected: state.kindFilter === "skill" }, "Agent Skills"),
    el("option", { value: "sandbox", selected: state.kindFilter === "sandbox" }, "Execution Sandboxes")
  );

  const matSelect = el(
    "select",
    {
      class: "select",
      "aria-label": "Filter by maturity",
      onChange: (e) => {
        state.maturityFilter = e.target.value;
        renderActiveTab();
      },
    },
    el("option", { value: "", selected: state.maturityFilter === "" }, "All Maturities"),
    ...["PUBLIC", "COMMUNITY", "UNDER_REVIEW", "DRAFT", "UNDER_DEVELOPMENT", "DEPRECATED", "RETIRED"].map((m) =>
      el("option", { value: m, selected: state.maturityFilter === m }, m)
    )
  );

  const retLabel = el(
    "label",
    { class: "row muted", style: { fontSize: "0.82rem", cursor: "pointer" } },
    el("input", {
      type: "checkbox",
      checked: state.includeRetired,
      onChange: (e) => {
        state.includeRetired = e.target.checked;
        renderActiveTab();
      },
    }),
    "Include retired"
  );

  const controls = el("div", { class: "filter-bar" }, searchInput, kindSelect, matSelect, retLabel);

  const cards =
    state.assets.length === 0
      ? el("div", { class: "panel muted" }, "No assets match the current filter criteria.")
      : el(
          "div",
          { class: "grid-cards" },
          state.assets.map((asset) =>
            el(
              "article",
              {
                class: "asset-card",
                style: { "--card-accent": getCommunityAccent(asset.community_slug) },
                tabindex: "0",
                onClick: () => openAssetDialog(asset.community_slug, asset.kind, asset.asset_id, asset.version),
                onKeydown: (e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    openAssetDialog(asset.community_slug, asset.kind, asset.asset_id, asset.version);
                  }
                },
              },
              el(
                "div",
                { class: "row-between" },
                el(
                  "div",
                  { class: "row" },
                  el("span", { class: "badge badge-kind" }, kindLabel(asset.kind)),
                  maturityBadge(asset.maturity)
                ),
                el("span", { class: "mono-xs muted" }, `v${asset.version}`)
              ),
              el("div", { style: { fontWeight: "700", fontSize: "1rem" } }, asset.title),
              el("div", { class: "muted", style: { fontSize: "0.84rem" } }, asset.summary),
              el(
                "div",
                { class: "row-between mt-1" },
                el(
                  "span",
                  { class: "mono-xs", style: { color: getCommunityAccent(asset.community_slug) } },
                  `${asset.community_slug}/${asset.asset_id}`
                ),
                el("span", { class: "mono-xs muted" }, asset.license)
              ),
              asset.tags?.length
                ? el(
                    "div",
                    { class: "row" },
                    asset.tags.slice(0, 4).map((t) => el("span", { class: "badge badge-under_development" }, `#${t}`))
                  )
                : null
            )
          )
        );

  clearAndAppend(root, statsRow, commPills, controls, cards);
}

function statCard(label, value, color) {
  return el(
    "div",
    { class: "stat-card" },
    el("div", { class: "stat-label" }, label),
    el("div", { class: "stat-value", style: { color } }, String(value))
  );
}

// ---------------------------------------------------------------------------
// Asset Detail & "Use in AI Agent" + Permanent Peer-Review Dialog
// ---------------------------------------------------------------------------

async function openAssetDialog(communitySlug, kind, assetId, version = null) {
  const dialog = document.getElementById("asset-dialog");
  if (!dialog) return;
  clearAndAppend(dialog, el("div", { class: "modal-body" }, "Loading asset telemetry…"));
  dialog.showModal();

  let detail;
  try {
    detail = await api.getAssetDetail(communitySlug, kind, assetId, version);
  } catch (err) {
    clearAndAppend(
      dialog,
      el("div", { class: "modal-header" }, el("strong", { id: "dialog-title" }, "Error"), closeDialogBtn(dialog)),
      el("div", { class: "modal-body" }, err.message)
    );
    return;
  }

  let activeSubtab = "agent";
  let refMode = "pinned";
  let selectedFile = Object.keys(detail.files || {})[0] || "";

  const renderModal = () => {
    const asset = detail.asset;
    const header = el(
      "div",
      { class: "modal-header" },
      el(
        "div",
        {},
        el(
          "div",
          { class: "row" },
          el("h2", { id: "dialog-title", style: { margin: 0, fontSize: "1.15rem" } }, asset.title),
          maturityBadge(asset.maturity),
          el("span", { class: "badge badge-kind" }, kindLabel(asset.kind)),
          el("span", { class: "mono-xs muted" }, `v${asset.version}`)
        ),
        el(
          "div",
          { class: "mono-xs muted mt-1" },
          `${asset.community_slug}/${asset.kind}/${asset.asset_id} · branch: ${asset.branch_name}` +
            (asset.git_tag ? ` · tag: ${asset.git_tag}` : "")
        )
      ),
      closeDialogBtn(dialog)
    );

    const subtabs = el(
      "div",
      { class: "subtabs" },
      ...["agent", "files", "reviews", "lifecycle"].map((t) => {
        const labels = {
          agent: "Use in AI Agent",
          files: `Files (${Object.keys(detail.files || {}).length})`,
          reviews: `Peer Reviews & Provenance (${detail.reviews.length})`,
          lifecycle: "Lifecycle Actions",
        };
        return el(
          "button",
          {
            class: `subtab ${activeSubtab === t ? "active" : ""}`,
            onClick: () => {
              activeSubtab = t;
              renderModal();
            },
          },
          labels[t]
        );
      })
    );

    const content = el("div", { class: "stack" });

    if (activeSubtab === "agent") {
      const toggle = el(
        "div",
        { class: "row-between" },
        el("span", { class: "muted", style: { fontSize: "0.84rem" } }, "Select addressing mode for AI agents:"),
        el(
          "div",
          { class: "row" },
          el(
            "button",
            {
              class: `pill-btn ${refMode === "pinned" ? "active" : ""}`,
              onClick: () => {
                refMode = "pinned";
                renderModal();
              },
            },
            `Pinned Reproducible (@v${asset.version})`
          ),
          el(
            "button",
            {
              class: `pill-btn ${refMode === "channel" ? "active" : ""}`,
              onClick: () => {
                refMode = "channel";
                renderModal();
              },
            },
            `Mutable Channel (@${asset.branch_name === "public" ? "public" : "community"})`
          )
        )
      );
      content.appendChild(toggle);

      const snippets = buildAgentSnippets(window.location.origin, asset, detail.files || {}, refMode);
      for (const s of snippets) {
        content.appendChild(
          el(
            "div",
            { class: "panel" },
            el(
              "div",
              { class: "row-between mb-1" },
              el("strong", { style: { fontSize: "0.85rem" } }, s.label),
              el("button", { class: "btn btn-sm", onClick: () => copyToClipboard(s.code, `Copied ${s.label}`) }, "Copy")
            ),
            el("pre", { class: "code-block" }, s.code)
          )
        );
      }
    } else if (activeSubtab === "files") {
      const fnames = Object.keys(detail.files || {});
      content.appendChild(
        el(
          "div",
          { class: "row" },
          fnames.map((f) =>
            el(
              "button",
              {
                class: `pill-btn ${selectedFile === f ? "active" : ""}`,
                onClick: () => {
                  selectedFile = f;
                  renderModal();
                },
              },
              f
            )
          )
        )
      );
      content.appendChild(el("pre", { class: "code-block" }, detail.files[selectedFile] || "(empty)"));
    } else if (activeSubtab === "reviews") {
      if (detail.git_tag_provenance) {
        content.appendChild(
          el(
            "div",
            { class: "panel" },
            el("div", { class: "stat-label mb-1" }, "Layer 3 · Immutable Annotated Git Tag Provenance"),
            el("pre", { class: "code-block" }, detail.git_tag_provenance)
          )
        );
      }
      content.appendChild(
        el(
          "div",
          { class: "stat-label" },
          "Layer 2 · Permanent BigQuery Review Attestation Ledger (retained forever even after branch deletion & retirement)"
        )
      );
      if (detail.reviews.length === 0) {
        content.appendChild(el("div", { class: "muted" }, "No recorded peer reviews for this asset yet."));
      } else {
        for (const r of detail.reviews) {
          content.appendChild(
            el(
              "div",
              { class: `review-card ${r.decision === "REQUEST_CHANGES" ? "changes" : ""}` },
              el(
                "div",
                { class: "row-between" },
                el(
                  "div",
                  { class: "row" },
                  el("strong", {}, r.reviewer_display_name || r.reviewer_user_id),
                  el("span", { class: `badge ${r.decision === "APPROVE" ? "badge-public" : "badge-under_review"}` }, r.decision),
                  el("span", { class: "badge badge-kind" }, r.source),
                  r.reviewer_orcid ? el("span", { class: "mono-xs muted" }, `ORCID ${r.reviewer_orcid}`) : null
                ),
                el("span", { class: "mono-xs muted" }, `v${r.version} · PR #${r.pr_number}`)
              ),
              r.comment ? el("p", { style: { margin: "0.45rem 0 0", fontSize: "0.85rem" } }, r.comment) : null,
              r.inline_comments?.length
                ? el(
                    "div",
                    { class: "mt-1 mono-xs muted" },
                    r.inline_comments.map((ic) => el("div", {}, `↳ ${ic.path}${ic.line ? `:${ic.line}` : ""} — ${ic.body}`))
                  )
                : null,
              r.pr_url
                ? el(
                    "div",
                    { class: "mt-1 mono-xs" },
                    el("a", { href: r.pr_url, target: "_blank", rel: "noopener" }, `Layer 1 · GitHub PR #${r.pr_number} Archive ↗`)
                  )
                : null
            )
          );
        }
      }
    } else if (activeSubtab === "lifecycle") {
      const canDev = userHasRole(asset.community_slug, ["AI_ASSET_DEVELOPER", "COMMUNITY_ADMIN"]);
      const canAdmin = userHasRole(asset.community_slug, ["COMMUNITY_ADMIN"]);

      if (asset.maturity === "COMMUNITY" && canDev) {
        content.appendChild(
          el(
            "div",
            { class: "panel row-between" },
            el("div", {}, el("strong", {}, "Promote COMMUNITY → PUBLIC"), el("div", { class: "muted", style: { fontSize: "0.82rem" } }, "Opens a scoped single-asset PR branched off `public` without leaking unrelated community assets.")),
            el(
              "button",
              {
                class: "btn btn-primary",
                onClick: async () => {
                  try {
                    const res = await api.promotePublic(asset.community_slug, asset.kind, asset.asset_id, {
                      version: asset.version,
                      target_maturity: "PUBLIC",
                    });
                    showToast(`Opened promotion PR #${res.pr.number} targeting public`);
                    dialog.close();
                    await refreshOpenPRCount();
                    state.tab = "workbench";
                    await renderActiveTab();
                  } catch (err) {
                    showToast(err.message, "error");
                  }
                },
              },
              "Open PUBLIC Promotion PR"
            )
          )
        );
      }

      if (["COMMUNITY", "PUBLIC"].includes(asset.maturity) && canDev) {
        const depReason = el("input", { class: "input", placeholder: "Deprecation reason (required)", style: { flex: "1" } });
        const depRepl = el("input", { class: "input", placeholder: "Replaced by (optional, e.g. community/kind/new-id)", style: { flex: "1" } });
        content.appendChild(
          el(
            "div",
            { class: "panel stack" },
            el("strong", {}, "Deprecate Asset (In-Place on Current Branch)"),
            el("div", { class: "row" }, depReason, depRepl),
            el(
              "button",
              {
                class: "btn btn-warn",
                style: { alignSelf: "flex-start" },
                onClick: async () => {
                  try {
                    await api.deprecateAsset(asset.community_slug, asset.kind, asset.asset_id, {
                      version: asset.version,
                      reason: depReason.value,
                      replaced_by: depRepl.value || null,
                    });
                    showToast("Asset marked DEPRECATED in-place");
                    dialog.close();
                    await renderActiveTab();
                  } catch (err) {
                    showToast(err.message, "error");
                  }
                },
              },
              "Deprecate Version"
            )
          )
        );
      }

      if (asset.maturity !== "RETIRED" && canAdmin) {
        const retReason = el("input", { class: "input", placeholder: "Retirement / emergency revocation reason", style: { flex: "1" } });
        const retMode = el(
          "select",
          { class: "select" },
          el("option", { value: "eol" }, "Standard EOL (pinned tag readable)"),
          el("option", { value: "hard_tombstone" }, "Emergency Revocation (410 Gone tombstone)")
        );
        content.appendChild(
          el(
            "div",
            { class: "panel stack" },
            el("strong", { style: { color: "#EF4444" } }, "Retire / Emergency Revoke (Admin Only)"),
            el("div", { class: "row" }, retReason, retMode),
            el(
              "button",
              {
                class: "btn btn-danger",
                style: { alignSelf: "flex-start" },
                onClick: async () => {
                  try {
                    await api.retireAsset(asset.community_slug, asset.kind, asset.asset_id, {
                      version: asset.version,
                      reason: retReason.value,
                      revocation_mode: retMode.value,
                    });
                    showToast("Asset retired (archive tag & review history preserved)");
                    dialog.close();
                    await renderActiveTab();
                  } catch (err) {
                    showToast(err.message, "error");
                  }
                },
              },
              "Retire Asset"
            )
          )
        );
      }

      if (asset.pr_number) {
        content.appendChild(
          el(
            "div",
            { class: "panel row-between" },
            el("span", {}, `Active/Historical Pull Request #${asset.pr_number}`),
            el(
              "button",
              {
                class: "btn btn-sm",
                onClick: () => {
                  dialog.close();
                  state.tab = "workbench";
                  state.selectedPR = { community: asset.community_slug, number: asset.pr_number };
                  renderActiveTab();
                },
              },
              "Open in Review Workbench →"
            )
          )
        );
      }
    }

    clearAndAppend(dialog, header, el("div", { class: "modal-body" }, subtabs, content));
  };

  renderModal();
}

function closeDialogBtn(dialog) {
  return el("button", { class: "btn btn-sm btn-ghost", onClick: () => dialog.close(), "aria-label": "Close dialog" }, "✕ Close");
}

// ---------------------------------------------------------------------------
// Workspace 2: Guided Asset Authoring Studio
// ---------------------------------------------------------------------------

async function renderStudio(root) {
  const s = state.studio;
  if (!s.files) {
    s.files = generateAssetTemplates({
      ...s,
      authorName: state.me?.user?.display_name,
      authorId: state.me?.user?.user_id,
    });
    s.activeFile = Object.keys(s.files)[1] || "asset.yaml";
  }

  const regenerate = () => {
    s.files = generateAssetTemplates({
      ...s,
      authorName: state.me?.user?.display_name,
      authorId: state.me?.user?.user_id,
    });
    s.activeFile = Object.keys(s.files)[1] || "asset.yaml";
    renderStudio(root);
  };

  const formPanel = el(
    "div",
    { class: "panel stack" },
    el(
      "div",
      { class: "row-between" },
      el("h2", { style: { margin: 0, fontSize: "1.05rem" } }, "Guided Asset Authoring Studio"),
      el("button", { class: "btn btn-sm", onClick: regenerate }, "Regenerate Standard Templates")
    ),
    el(
      "div",
      { class: "grid-2" },
      labeledField(
        "Community",
        el(
          "select",
          {
            class: "select",
            style: { width: "100%" },
            onChange: (e) => {
              s.community = e.target.value;
              regenerate();
            },
          },
          state.communities.map((c) => el("option", { value: c.slug, selected: c.slug === s.community }, `${c.name} (${c.slug})`))
        )
      ),
      labeledField(
        "Asset Kind",
        el(
          "select",
          {
            class: "select",
            style: { width: "100%" },
            onChange: (e) => {
              s.kind = e.target.value;
              regenerate();
            },
          },
          el("option", { value: "mcp_server", selected: s.kind === "mcp_server" }, "MCP Server (server.json)"),
          el("option", { value: "skill", selected: s.kind === "skill" }, "Agent Skill (agentskills.io SKILL.md)"),
          el("option", { value: "sandbox", selected: s.kind === "sandbox" }, "Execution Sandbox (Dockerfile + sandbox.yaml)")
        )
      ),
      labeledField(
        "Asset ID (kebab-case)",
        el("input", {
          class: "input",
          style: { width: "100%" },
          value: s.id,
          onInput: (e) => { s.id = e.target.value.trim(); },
        })
      ),
      labeledField(
        "SemVer Version",
        el("input", {
          class: "input",
          style: { width: "100%" },
          value: s.version,
          onInput: (e) => { s.version = e.target.value.trim(); },
        })
      ),
      labeledField(
        "Title",
        el("input", {
          class: "input",
          style: { width: "100%" },
          value: s.title,
          onInput: (e) => { s.title = e.target.value; },
        })
      ),
      labeledField(
        "Target Curated Channel",
        el(
          "select",
          {
            class: "select",
            style: { width: "100%" },
            onChange: (e) => { s.targetChannel = e.target.value; },
          },
          el("option", { value: "COMMUNITY", selected: s.targetChannel === "COMMUNITY" }, "COMMUNITY"),
          el("option", { value: "PUBLIC", selected: s.targetChannel === "PUBLIC" }, "PUBLIC (Fast-Track)")
        )
      )
    ),
    labeledField(
      "Summary",
      el("input", {
        class: "input",
        style: { width: "100%" },
        value: s.summary,
        onInput: (e) => { s.summary = e.target.value; },
      })
    )
  );

  // File editor tabs
  const fileTabs = el(
    "div",
    { class: "row mb-1" },
    ...Object.keys(s.files).map((fname) =>
      el(
        "button",
        {
          class: `pill-btn ${s.activeFile === fname ? "active" : ""}`,
          onClick: () => {
            s.activeFile = fname;
            renderStudio(root);
          },
        },
        fname
      )
    ),
    el(
      "button",
      {
        class: "btn btn-sm btn-ghost",
        onClick: () => {
          const name = window.prompt("New relative file path (e.g. references/notes.md):");
          if (name && !name.includes("..")) {
            s.files[name.trim()] = "";
            s.activeFile = name.trim();
            renderStudio(root);
          }
        },
      },
      "+ Add File"
    )
  );

  const editor = el("textarea", {
    class: "textarea",
    rows: "15",
    value: s.files[s.activeFile] ?? "",
    onInput: (e) => {
      s.files[s.activeFile] = e.target.value;
    },
  });

  const actionRow = el(
    "div",
    { class: "row mt-2" },
    el(
      "button",
      {
        class: "btn",
        onClick: async () => {
          try {
            const res = await api.saveAsset(s.community, s.kind, s.id, {
              version: s.version,
              files: s.files,
              target_channel: s.targetChannel,
            });
            showToast(`Saved on ephemeral branch ${res.branch_name}`);
          } catch (err) {
            showToast(err.message, "error");
          }
        },
      },
      "1. Save (UNDER_DEVELOPMENT)"
    ),
    el(
      "button",
      {
        class: "btn btn-primary",
        onClick: async () => {
          try {
            await api.saveAsset(s.community, s.kind, s.id, {
              version: s.version,
              files: s.files,
              target_channel: s.targetChannel,
            });
            const res = await api.submitDraft(s.community, s.kind, s.id, {
              version: s.version,
              target_maturity: s.targetChannel,
            });
            s.lastGateResult = res.policy_gate;
            showToast(`Opened Draft PR #${res.pr.number}`);
            await refreshOpenPRCount();
            renderStudio(root);
          } catch (err) {
            showToast(err.message, "error");
          }
        },
      },
      "2. Submit Draft PR (DRAFT)"
    ),
    el(
      "button",
      {
        class: "btn btn-success",
        onClick: async () => {
          try {
            await api.saveAsset(s.community, s.kind, s.id, {
              version: s.version,
              files: s.files,
              target_channel: s.targetChannel,
            });
            const res = await api.requestReview(s.community, s.kind, s.id, {
              version: s.version,
              target_maturity: s.targetChannel,
            });
            s.lastGateResult = res.policy_gate;
            showToast(`PR #${res.pr.number} marked Ready for Review (UNDER_REVIEW)`);
            await refreshOpenPRCount();
            state.selectedPR = { community: s.community, number: res.pr.number };
            state.tab = "workbench";
            await renderActiveTab();
          } catch (err) {
            showToast(err.message, "error");
          }
        },
      },
      "3. Request Peer Review (UNDER_REVIEW)"
    )
  );

  const editorPanel = el("div", { class: "panel mt-2" }, fileTabs, editor, actionRow);
  const gatePanel = s.lastGateResult ? renderPolicyGateSummary(s.lastGateResult) : null;

  clearAndAppend(root, formPanel, editorPanel, gatePanel);
}

function labeledField(label, inputEl) {
  return el(
    "label",
    { class: "stack", style: { gap: "0.25rem" } },
    el("span", { class: "stat-label" }, label),
    inputEl
  );
}

// ---------------------------------------------------------------------------
// Workspace 3: Promotion & Peer-Review Workbench
// ---------------------------------------------------------------------------

async function renderWorkbench(root) {
  if (!state.me?.authenticated) {
    clearAndAppend(root, el("div", { class: "panel muted" }, "Sign in to access the Promotion & Peer-Review Workbench."));
    return;
  }

  const allPRs = [];
  for (const comm of state.communities) {
    try {
      const prs = await api.listPRs(comm.slug, "all");
      allPRs.push(...prs);
    } catch {
      // ignore communities user isn't a member of
    }
  }
  state.openPRs = allPRs;

  const listPanel = el(
    "div",
    { class: "panel stack" },
    el("h2", { style: { margin: 0, fontSize: "1.05rem" } }, "Pull Requests Across Communities"),
    allPRs.length === 0
      ? el("div", { class: "muted" }, "No asset Pull Requests yet. Create one in Authoring Studio.")
      : el(
          "div",
          { class: "stack" },
          allPRs.map((pr) => {
            const pg = pr.policy_gate;
            const selected =
              state.selectedPR &&
              state.selectedPR.community === pr.community_slug &&
              state.selectedPR.number === pr.number;
            return el(
              "div",
              {
                class: "check-row",
                style: {
                  cursor: "pointer",
                  border: selected ? "1px solid var(--accent-primary)" : "1px solid var(--border-subtle)",
                },
                onClick: () => {
                  state.selectedPR = { community: pr.community_slug, number: pr.number };
                  renderWorkbench(root);
                },
              },
              el(
                "div",
                {},
                el(
                  "div",
                  { class: "row" },
                  el("strong", {}, `#${pr.number} ${pr.title}`),
                  pr.merged
                    ? el("span", { class: "badge badge-public" }, "MERGED")
                    : pr.draft
                      ? el("span", { class: "badge badge-draft" }, "DRAFT PR")
                      : el("span", { class: "badge badge-under_review" }, "UNDER REVIEW")
                ),
                el(
                  "div",
                  { class: "mono-xs muted mt-1" },
                  `${pr.community_slug} · ${pr.head_branch} → ${pr.base_branch}`
                )
              ),
              pg
                ? el(
                    "div",
                    { style: { textAlign: "right" } },
                    el(
                      "span",
                      { class: `badge ${pg.passed ? "badge-public" : "badge-under_review"}` },
                      `Quorum ${pg.valid_approvals}/${pg.required_approvals}`
                    )
                  )
                : null
            );
          })
        )
  );

  if (!state.selectedPR && allPRs.length > 0) {
    const firstOpen = allPRs.find((p) => p.state === "open") || allPRs[0];
    state.selectedPR = { community: firstOpen.community_slug, number: firstOpen.number };
  }

  let detailPanel = el("div", { class: "panel muted" }, "Select a Pull Request to inspect diffs, guardrails, and reviews.");
  if (state.selectedPR) {
    try {
      const d = await api.getPRDetail(state.selectedPR.community, state.selectedPR.number);
      detailPanel = buildPRDetailPanel(state.selectedPR.community, d, root);
    } catch (err) {
      detailPanel = el("div", { class: "panel muted" }, `Failed to load PR: ${err.message}`);
    }
  }

  clearAndAppend(root, el("div", { class: "stack" }, listPanel, detailPanel));
}

function renderPolicyGateSummary(pg) {
  const pct = pg.required_approvals > 0 ? Math.min(100, Math.round((pg.valid_approvals / pg.required_approvals) * 100)) : 100;
  return el(
    "div",
    { class: "panel stack mt-2" },
    el(
      "div",
      { class: "row-between" },
      el("strong", {}, `sciaigov/policy-gate · ${pg.source_maturity} → ${pg.target_maturity}`),
      el("span", { class: `badge ${pg.passed ? "badge-public" : "badge-retired"}` }, pg.passed ? "PASS" : "BLOCKED")
    ),
    el(
      "div",
      {},
      el("div", { class: "row-between mono-xs" }, el("span", {}, "Peer-Review Quorum (SoD enforced)"), el("span", {}, `${pg.valid_approvals} / ${pg.required_approvals} approvals`)),
      el("div", { class: "quorum-bar" }, el("div", { class: "quorum-fill", style: { width: `${pct}%` } }))
    ),
    pg.reviewer_votes?.length
      ? el(
          "div",
          { class: "row" },
          pg.reviewer_votes.map((v) =>
            el(
              "span",
              { class: `badge ${v.counted_toward_quorum && v.decision === "APPROVE" ? "badge-public" : "badge-under_review"}`, title: v.exclusion_reason || "" },
              `${v.display_name}: ${v.decision}${v.counted_toward_quorum ? "" : " (excluded: SoD/role)"}`
            )
          )
        )
      : null,
    el(
      "div",
      {},
      pg.validation_report.checks.map((c) =>
        el(
          "div",
          { class: "check-row" },
          el("span", { class: "mono-xs" }, `${c.passed ? "✓" : "✕"} ${c.name}`),
          el("span", { class: "muted", style: { fontSize: "0.8rem" } }, c.message)
        )
      )
    ),
    pg.blocking_reasons?.length
      ? el(
          "div",
          { style: { color: "#fca5a5", fontSize: "0.82rem" } },
          pg.blocking_reasons.map((r) => el("div", {}, `• ${r}`))
        )
      : null
  );
}

function buildPRDetailPanel(communitySlug, d, root) {
  const pr = d.pr;
  const pg = d.policy_gate;

  const header = el(
    "div",
    { class: "row-between" },
    el(
      "div",
      {},
      el("h3", { style: { margin: 0 } }, `PR #${pr.number} · ${pr.title}`),
      el(
        "div",
        { class: "mono-xs muted mt-1" },
        `${pr.head_branch} (${pr.head_sha.slice(0, 10)}) → ${pr.base_branch} · `,
        el("a", { href: pr.html_url, target: "_blank", rel: "noopener" }, "View on GitHub ↗")
      )
    ),
    pr.state === "open" && pg
      ? el(
          "button",
          {
            class: "btn btn-success",
            disabled: !pg.passed,
            title: pg.passed ? "Merge PR and tag release" : "Policy Gate must pass before merge",
            onClick: async () => {
              try {
                await api.completePromotion(communitySlug, d.asset_kind, d.asset_id, {
                  pr_number: pr.number,
                  version: d.version,
                  source_maturity: pg.source_maturity,
                  target_maturity: pg.target_maturity,
                });
                showToast(`Promoted ${d.asset_id} v${d.version} to ${pg.target_maturity}!`);
                await refreshOpenPRCount();
                await renderWorkbench(root);
              } catch (err) {
                showToast(err.message, "error");
              }
            },
          },
          `Complete Promotion → ${pg.target_maturity}`
        )
      : null
  );

  // Diff viewer
  const diffsSection = el(
    "div",
    { class: "stack mt-2" },
    el("div", { class: "stat-label" }, `Changed Files (${d.diffs.length})`),
    ...d.diffs.map((df) =>
      el(
        "details",
        { open: true, class: "panel" },
        el("summary", { class: "mono-xs", style: { cursor: "pointer", fontWeight: "700" } }, `[${df.status.toUpperCase()}] ${df.path}`),
        el("pre", { class: "code-block mt-1" }, df.after || df.before || "(empty)")
      )
    )
  );

  // Interactive Review Form (for REVIEWER / COMMUNITY_ADMIN on open PRs)
  let reviewForm = null;
  if (pr.state === "open" && pg && userHasRole(communitySlug, ["REVIEWER", "COMMUNITY_ADMIN"])) {
    const checklistState = {};
    const checklistItems = pg.effective_policy.review_checklist || [];
    const checklistEls = checklistItems.map((item) => {
      checklistState[item] = true;
      return el(
        "label",
        { class: "row", style: { fontSize: "0.83rem", cursor: "pointer" } },
        el("input", {
          type: "checkbox",
          checked: true,
          onChange: (e) => { checklistState[item] = e.target.checked; },
        }),
        item
      );
    });
    const commentBox = el("textarea", {
      class: "textarea",
      rows: "3",
      placeholder: "Peer review notes, scientific verification findings, or requested changes…",
    });
    const inlinePath = el("input", {
      class: "input input-sm",
      placeholder: "Optional inline file path (e.g. SKILL.md)",
      style: { flex: "1" },
    });
    const inlineNote = el("input", {
      class: "input input-sm",
      placeholder: "Optional inline comment",
      style: { flex: "2" },
    });

    const submitDecision = async (decision, returnToDraft = false) => {
      try {
        const inline = inlinePath.value.trim() && inlineNote.value.trim()
          ? [{ path: inlinePath.value.trim(), body: inlineNote.value.trim() }]
          : [];
        await api.submitPRReview(communitySlug, pr.number, {
          asset_kind: d.asset_kind,
          asset_id: d.asset_id,
          version: d.version,
          source_maturity: pg.source_maturity,
          target_maturity: pg.target_maturity,
          decision,
          comment: commentBox.value,
          checklist: checklistState,
          inline_comments: inline,
          return_to_draft: returnToDraft,
        });
        showToast(`Recorded permanent ${decision} review attestation`);
        await renderWorkbench(root);
      } catch (err) {
        showToast(err.message, "error");
      }
    };

    reviewForm = el(
      "div",
      { class: "panel stack mt-2" },
      el("strong", {}, "Submit Peer Review Attestation (Permanent 3-Layer Ledger)"),
      ...checklistEls,
      commentBox,
      el("div", { class: "row" }, inlinePath, inlineNote),
      el(
        "div",
        { class: "row" },
        el("button", { class: "btn btn-success", onClick: () => submitDecision("APPROVE") }, "✓ Approve Promotion"),
        el("button", { class: "btn btn-warn", onClick: () => submitDecision("REQUEST_CHANGES", true) }, "↺ Request Changes (Return to Draft)")
      )
    );
  }

  // Recorded reviews
  const reviewsEl = el(
    "div",
    { class: "stack mt-2" },
    el("div", { class: "stat-label" }, `Recorded Reviews on PR #${pr.number} (${d.reviews.length})`),
    d.reviews.length === 0
      ? el("div", { class: "muted", style: { fontSize: "0.84rem" } }, "No reviews submitted yet. Use the persona switcher to test 3 independent reviewers (Bob, Carol, Dave)!")
      : d.reviews.map((r) =>
          el(
            "div",
            { class: `review-card ${r.decision === "REQUEST_CHANGES" ? "changes" : ""}` },
            el(
              "div",
              { class: "row-between" },
              el("strong", {}, `${r.reviewer_display_name || r.reviewer_user_id} (${r.source})`),
              el("span", { class: `badge ${r.decision === "APPROVE" ? "badge-public" : "badge-under_review"}` }, r.decision)
            ),
            r.comment ? el("div", { class: "mt-1", style: { fontSize: "0.84rem" } }, r.comment) : null
          )
        )
  );

  return el("div", { class: "panel stack" }, header, pg ? renderPolicyGateSummary(pg) : null, reviewForm, reviewsEl, diffsSection);
}

// ---------------------------------------------------------------------------
// Workspace 4: Community & Platform Governance Console
// ---------------------------------------------------------------------------

async function renderGovernance(root) {
  const commSelect = el(
    "select",
    {
      class: "select",
      onChange: (e) => {
        state.govCommunity = e.target.value;
        renderGovernance(root);
      },
    },
    state.communities.map((c) => el("option", { value: c.slug, selected: c.slug === state.govCommunity }, `${c.name} (${c.slug})`))
  );

  const subtabs = el(
    "div",
    { class: "subtabs" },
    ...[
      ["policies", "Per-Step Quorums & Guardrails"],
      ["members", "Members & RBAC"],
      ["tokens", "Agent API Tokens (PATs)"],
      ["audit", "Audit Log & Telemetry"],
    ].map(([id, label]) =>
      el(
        "button",
        {
          class: `subtab ${state.govSubtab === id ? "active" : ""}`,
          onClick: () => {
            state.govSubtab = id;
            renderGovernance(root);
          },
        },
        label
      )
    )
  );

  const body = el("div", { class: "stack" });

  if (state.govSubtab === "policies") {
    const policies = await api.getCommunityPolicies(state.govCommunity);
    const canEdit = userHasRole(state.govCommunity, ["COMMUNITY_ADMIN"]);
    const rows = policies.map((p) => {
      const quorumInput = el("input", {
        type: "number",
        min: String(p.platform_floor_min_peer_approvals),
        max: "20",
        value: String(p.min_peer_approvals),
        class: "input input-sm",
        style: { width: "74px" },
        disabled: !canEdit,
      });
      const saveBtn = canEdit
        ? el(
            "button",
            {
              class: "btn btn-sm btn-primary",
              onClick: async () => {
                try {
                  await api.updateCommunityPolicy(state.govCommunity, {
                    source_maturity: p.source_maturity,
                    target_maturity: p.target_maturity,
                    min_peer_approvals: Number(quorumInput.value),
                    allow_fast_track_public: p.allow_fast_track_public,
                    enforce_sod: p.enforce_sod,
                    require_non_root_sandbox: p.require_non_root_sandbox,
                    block_critical_cves: p.block_critical_cves,
                    required_checks: p.required_checks,
                    review_checklist: p.review_checklist,
                  });
                  showToast(`Updated quorum for ${p.source_maturity} → ${p.target_maturity}`);
                  renderGovernance(root);
                } catch (err) {
                  showToast(err.message, "error");
                }
              },
            },
            "Save"
          )
        : el("span", { class: "muted mono-xs" }, "read-only");

      return el(
        "tr",
        {},
        el("td", { class: "mono-xs" }, `${p.source_maturity} → ${p.target_maturity}`),
        el("td", { class: "mono-xs" }, `>= ${p.platform_floor_min_peer_approvals} (locked floor)`),
        el("td", {}, quorumInput),
        el("td", { class: "mono-xs muted" }, (p.required_checks || []).slice(0, 4).join(", ")),
        el("td", {}, saveBtn)
      );
    });

    body.appendChild(
      el(
        "div",
        { class: "panel" },
        el("p", { class: "muted", style: { marginTop: 0, fontSize: "0.84rem" } }, "Community Admins can configure review quorums independently for each workflow step, bounded below by the non-bypassable Platform Floor."),
        el(
          "table",
          { class: "data-table" },
          el(
            "thead",
            {},
            el("tr", {}, el("th", {}, "Workflow Step"), el("th", {}, "Platform Floor"), el("th", {}, "Community Quorum"), el("th", {}, "Automated Checks"), el("th", {}, "Action"))
          ),
          el("tbody", {}, rows)
        )
      )
    );
  } else if (state.govSubtab === "members") {
    try {
      const [members, allUsers] = await Promise.all([api.listMembers(state.govCommunity), api.listUsers()]);
      const canManage = userHasRole(state.govCommunity, ["COMMUNITY_ADMIN"]);

      if (canManage) {
        const uSel = el("select", { class: "select" }, allUsers.map((u) => el("option", { value: u.user_id }, u.display_name)));
        const rSel = el(
          "select",
          { class: "select" },
          ["COMMUNITY_ADMIN", "REVIEWER", "AI_ASSET_DEVELOPER", "SCIENCE_USER"].map((r) => el("option", { value: r }, r))
        );
        body.appendChild(
          el(
            "div",
            { class: "panel row" },
            el("strong", {}, "Assign / Revoke Role:"),
            uSel,
            rSel,
            el(
              "button",
              {
                class: "btn btn-sm btn-primary",
                onClick: async () => {
                  try {
                    await api.updateMemberRole(state.govCommunity, { user_id: uSel.value, role: rSel.value, action: "GRANT", reason: "Granted via Governance Console" });
                    showToast("Role granted");
                    renderGovernance(root);
                  } catch (err) { showToast(err.message, "error"); }
                },
              },
              "Grant"
            ),
            el(
              "button",
              {
                class: "btn btn-sm btn-danger",
                onClick: async () => {
                  try {
                    await api.updateMemberRole(state.govCommunity, { user_id: uSel.value, role: rSel.value, action: "REVOKE", reason: "Revoked via Governance Console" });
                    showToast("Role revoked");
                    renderGovernance(root);
                  } catch (err) { showToast(err.message, "error"); }
                },
              },
              "Revoke"
            )
          )
        );
      }

      body.appendChild(
        el(
          "div",
          { class: "panel" },
          el(
            "table",
            { class: "data-table" },
            el("thead", {}, el("tr", {}, el("th", {}, "Member"), el("th", {}, "GitHub / ORCID"), el("th", {}, "Roles"))),
            el(
              "tbody",
              {},
              members.map((m) =>
                el(
                  "tr",
                  {},
                  el("td", {}, el("strong", {}, m.user.display_name)),
                  el("td", { class: "mono-xs muted" }, `${m.user.github_username ? `@${m.user.github_username}` : "UI-only"} ${m.user.orcid ? `· ${m.user.orcid}` : ""}`),
                  el("td", {}, el("div", { class: "row" }, m.roles.map((r) => el("span", { class: "badge badge-community" }, r))))
                )
              )
            )
          )
        )
      );
    } catch (err) {
      body.appendChild(el("div", { class: "panel muted" }, err.message));
    }
  } else if (state.govSubtab === "tokens") {
    try {
      const tokens = await api.listTokens();
      const nameInput = el("input", { class: "input", placeholder: "Token name (e.g. claude-code-helio)" });
      const createdBox = el("div", {});

      body.appendChild(
        el(
          "div",
          { class: "panel stack" },
          el("strong", {}, "Create Scoped Agent Bearer Token (PAT)"),
          el(
            "div",
            { class: "row" },
            nameInput,
            el(
              "button",
              {
                class: "btn btn-primary",
                onClick: async () => {
                  try {
                    const res = await api.createToken({ name: nameInput.value || "agent-token", community_slug: state.govCommunity });
                    clearAndAppend(
                      createdBox,
                      el(
                        "div",
                        { class: "panel mt-1" },
                        el("div", { class: "row-between mb-1" }, el("strong", { style: { color: "#10B981" } }, "Token Created (copy now — shown once):"), el("button", { class: "btn btn-sm", onClick: () => copyToClipboard(res.token, "Token copied!") }, "Copy Token")),
                        el("pre", { class: "code-block" }, res.token)
                      )
                    );
                    showToast("API token created");
                  } catch (err) { showToast(err.message, "error"); }
                },
              },
              "Generate Token"
            )
          ),
          createdBox
        )
      );
      body.appendChild(
        el(
          "div",
          { class: "panel" },
          el(
            "table",
            { class: "data-table" },
            el("thead", {}, el("tr", {}, el("th", {}, "Name"), el("th", {}, "ID"), el("th", {}, "Expires"), el("th", {}, "Action"))),
            el(
              "tbody",
              {},
              tokens.map((t) =>
                el(
                  "tr",
                  {},
                  el("td", {}, t.name),
                  el("td", { class: "mono-xs muted" }, t.token_id),
                  el("td", { class: "mono-xs muted" }, t.expires_at ? t.expires_at.slice(0, 10) : "Never"),
                  el(
                    "td",
                    {},
                    el(
                      "button",
                      {
                        class: "btn btn-sm btn-danger",
                        onClick: async () => {
                          await api.revokeToken(t.token_id);
                          showToast("Token revoked");
                          renderGovernance(root);
                        },
                      },
                      "Revoke"
                    )
                  )
                )
              )
            )
          )
        )
      );
    } catch (err) {
      body.appendChild(el("div", { class: "panel muted" }, err.message));
    }
  } else if (state.govSubtab === "audit") {
    try {
      const [events, tel] = await Promise.all([
        api.listAudit(state.govCommunity),
        api.getTelemetry(state.govCommunity),
      ]);
      body.appendChild(
        el(
          "div",
          { class: "panel" },
          el("div", { class: "row-between mb-1" }, el("strong", {}, "Agent Artifact Adoption Telemetry"), el("span", { class: "mono-xs muted" }, `Total requests: ${tel.total_requests}`)),
          tel.top_assets?.length
            ? el(
                "table",
                { class: "data-table" },
                el("thead", {}, el("tr", {}, el("th", {}, "Kind"), el("th", {}, "Asset"), el("th", {}, "Requests"), el("th", {}, "Avg Latency"))),
                el("tbody", {}, tel.top_assets.map((x) => el("tr", {}, el("td", {}, x.kind), el("td", { class: "mono-xs" }, x.asset_id), el("td", { class: "mono-xs" }, String(x.requests)), el("td", { class: "mono-xs" }, `${x.avg_latency_ms} ms`))))
              )
            : el("div", { class: "muted", style: { fontSize: "0.84rem" } }, "No agent downloads recorded yet — fetch any asset URL to populate live telemetry.")
        )
      );
      body.appendChild(
        el(
          "div",
          { class: "panel" },
          el("strong", { class: "mb-1", style: { display: "block" } }, "Immutable Governance Audit Log"),
          el(
            "table",
            { class: "data-table" },
            el("thead", {}, el("tr", {}, el("th", {}, "Timestamp"), el("th", {}, "Action"), el("th", {}, "Actor"), el("th", {}, "Target"))),
            el(
              "tbody",
              {},
              events.map((e) =>
                el(
                  "tr",
                  {},
                  el("td", { class: "mono-xs muted" }, e.timestamp.replace("T", " ").slice(0, 19)),
                  el("td", {}, el("span", { class: "badge badge-kind" }, e.action)),
                  el("td", { class: "mono-xs" }, `${e.actor_user_id} (${e.actor_source})`),
                  el("td", { class: "mono-xs muted" }, e.target_ref)
                )
              )
            )
          )
        )
      );
    } catch (err) {
      body.appendChild(el("div", { class: "panel muted" }, err.message));
    }
  }

  clearAndAppend(
    root,
    el("div", { class: "row-between mb-2" }, el("h2", { style: { margin: 0, fontSize: "1.15rem" } }, "Community Governance Console"), el("div", { class: "row" }, el("span", { class: "muted" }, "Community:"), commSelect)),
    subtabs,
    body
  );
}

// ---------------------------------------------------------------------------
// Workspace 5: Future Assets Roadmap
// ---------------------------------------------------------------------------

const FUTURE_ASSETS = [
  {
    id: "agents",
    title: "Agents",
    kindTag: "kind: agent",
    category: "agents",
    categoryLabel: "AI & Agent Assets",
    accent: "#00D1FF",
    description:
      "Autonomous, peer-reviewed domain research agents composed from curated MCP servers, Agent Skills, Execution Sandboxes, hooks, and behavioral guardrails.",
    provisioning: "Polymorphic asset.yaml kind + typed dependencies[] graph with SemVer constraints.",
  },
  {
    id: "agent-templates",
    title: "Agent Templates",
    kindTag: "kind: agent_template",
    category: "agents",
    categoryLabel: "AI & Agent Assets",
    accent: "#00D1FF",
    description:
      "Parameterized starter blueprints enabling scientists to instantiate new mission-specific research agents from community-vetted architectures.",
    provisioning: "Supported under the shared asset.yaml governance envelope, SemVer tags, and PR lifecycle.",
  },
  {
    id: "embeddings",
    title: "Embeddings",
    kindTag: "kind: embedding",
    category: "data",
    categoryLabel: "Data & Science Specs",
    accent: "#8B5CF6",
    description:
      "Curated scientific vector indices and representation models (e.g., solar magnetogram or lunar DEM embeddings) with full dataset provenance and integrity digests.",
    provisioning: "storage_refs[] (gcs://, hf://, doi: + SHA-256) keeps large binaries out of Git.",
  },
  {
    id: "data-assets",
    title: "Data Assets",
    kindTag: "kind: data_asset",
    category: "data",
    categoryLabel: "Data & Science Specs",
    accent: "#8B5CF6",
    description:
      "Governed scientific datasets, benchmark splits, and Zarr/NetCDF/Parquet manifests with formal DOI citations, SPDX licenses, and community access policies.",
    provisioning: "storage_refs[] + scholarly references (doi, citation_bibtex, domain_taxonomy).",
  },
  {
    id: "science-specs",
    title: "Science Specs (Spec-Driven Development)",
    kindTag: "kind: science_spec",
    category: "data",
    categoryLabel: "Data & Science Specs",
    accent: "#8B5CF6",
    description:
      "Versioned, peer-reviewed specifications for scientific algorithms, data preprocessing toolsets, and predictive models that drive reproducible AI-assisted implementation.",
    provisioning: "asset.yaml scholarly provenance (ORCID, DOI, BibTeX) + dependency links to skills & sandboxes.",
  },
  {
    id: "hosted-mcp",
    title: "Hosted MCP Servers",
    kindTag: "deploymentMode: platform_hosted",
    category: "runtime",
    categoryLabel: "Compute & Runtime",
    accent: "#10B981",
    description:
      "Turnkey serverless hosting of community MCP servers directly inside the platform so researchers can publish live remote tools without managing cloud infrastructure.",
    provisioning: "server.json _meta.ai.fdl.sciaigov.deploymentMode + stable /assets/.../server.json indirection.",
  },
  {
    id: "sandbox-orchestration",
    title: "External Sandbox Orchestration",
    kindTag: "GCP · AWS · Slurm HPC",
    category: "runtime",
    categoryLabel: "Compute & Runtime",
    accent: "#10B981",
    description:
      "Managed execution of vetted Execution Sandboxes across external compute backends including Google Cloud Batch, AWS Batch, and Slurm/Apptainer HPC clusters.",
    provisioning: "sandbox.yaml already declares CPU/RAM/GPU resources, architectures, network_policy & Apptainer hints.",
  },
  {
    id: "pre-post-hooks",
    title: "Pre/Post Hooks",
    kindTag: "kind: hook",
    category: "guardrails",
    categoryLabel: "Governance & Guardrails",
    accent: "#FFB020",
    description:
      "Deterministic hooks executed before or after agent tool calls and asset lifecycle transitions for telemetry capture, input/output filtering, and quota enforcement.",
    provisioning: "Lifecycle hook seam in gitops/ + runtime kind: hook attachable via dependencies[].",
  },
  {
    id: "principled-guardrails",
    title: "Principled Guardrails (AGENTS.md, CLAUDE.md)",
    kindTag: "kind: guardrail",
    category: "guardrails",
    categoryLabel: "Governance & Guardrails",
    accent: "#FFB020",
    description:
      "Community-curated behavioral charters, scientific rigor instructions, and safety rulesets (AGENTS.md, CLAUDE.md) directly loadable by coding assistants and agents.",
    provisioning: "Polymorphic kind: guardrail + canonical /assets/{community}/guardrail/... delivery URLs.",
  },
  {
    id: "workflow-gates",
    title: "Workflow Gates & Humans-in-the-Loop (HITL)",
    kindTag: "kind: workflow_gate",
    category: "guardrails",
    categoryLabel: "Governance & Guardrails",
    accent: "#FFB020",
    description:
      "Composable approval gates—including human-in-the-loop domain/ethics sign-offs and external verification webhooks—enforced across agent workflows and promotions.",
    provisioning: "Policy rules model stages as typed gates[] backed by the immutable BigQuery review ledger.",
  },
];

function renderFutureAssets(root) {
  const categories = [
    ["all", `All Planned (${FUTURE_ASSETS.length})`],
    ["agents", "AI & Agent Assets"],
    ["data", "Data & Science Specs"],
    ["runtime", "Compute & Runtime"],
    ["guardrails", "Governance & Guardrails"],
  ];

  const filtered =
    state.futureCategory === "all"
      ? FUTURE_ASSETS
      : FUTURE_ASSETS.filter((item) => item.category === state.futureCategory);

  const intro = el(
    "div",
    { class: "panel mb-2" },
    el(
      "div",
      { class: "row-between" },
      el(
        "div",
        {},
        el("h2", { style: { margin: 0, fontSize: "1.15rem" } }, "Future AI Assets & Platform Capabilities"),
        el(
          "p",
          { class: "muted", style: { margin: "0.35rem 0 0", fontSize: "0.86rem", maxWidth: "78ch" } },
          "SciAIGov launches with MCP Servers, Agent Skills (agentskills.io), and Execution Sandboxes. The underlying asset.yaml envelope, dependency graph, storage references, and policy gate engine are already provisioned to onboard these upcoming asset classes and capabilities without breaking changes."
        )
      ),
      el("span", { class: "badge badge-draft" }, "ROADMAP · 10 EXTENSIONS")
    )
  );

  const filterBar = el(
    "div",
    { class: "filter-bar" },
    categories.map(([catId, label]) =>
      el(
        "button",
        {
          class: `pill-btn ${state.futureCategory === catId ? "active" : ""}`,
          onClick: () => {
            state.futureCategory = catId;
            renderFutureAssets(root);
          },
        },
        label
      )
    )
  );

  const grid = el(
    "div",
    { class: "grid-cards" },
    filtered.map((item) =>
      el(
        "article",
        {
          class: "asset-card",
          style: { "--card-accent": item.accent, cursor: "default" },
        },
        el(
          "div",
          { class: "row-between" },
          el("span", { class: "badge badge-kind" }, item.categoryLabel),
          el("span", { class: "mono-xs", style: { color: item.accent } }, item.kindTag)
        ),
        el("div", { style: { fontWeight: "700", fontSize: "1.02rem" } }, item.title),
        el("p", { class: "muted", style: { margin: 0, fontSize: "0.85rem", flex: "1" } }, item.description),
        el(
          "div",
          {
            class: "mt-1",
            style: {
              padding: "0.5rem 0.65rem",
              borderRadius: "6px",
              background: "var(--bg-elev)",
              border: "1px solid var(--border-subtle)",
              fontSize: "0.76rem",
            },
          },
          el("span", { class: "stat-label", style: { display: "block", marginBottom: "0.15rem" } }, "Provisioned in v1"),
          el("span", { class: "mono-xs muted" }, item.provisioning)
        )
      )
    )
  );

  clearAndAppend(root, intro, filterBar, grid);
}

// ---------------------------------------------------------------------------
// New Community Modal (Platform Admin)
// ---------------------------------------------------------------------------

function openNewCommunityDialog() {
  const dialog = document.getElementById("action-dialog");
  if (!dialog) return;
  const slug = el("input", { class: "input", placeholder: "earth-systems" });
  const name = el("input", { class: "input", placeholder: "Earth Systems Lab" });
  const desc = el("input", { class: "input", placeholder: "Climate, hydrology, and wildfire AI assets" });
  const accent = el("input", { class: "input", value: "#10B981" });
  const quorum = el("input", { class: "input", type: "number", value: "3", min: "1", max: "20" });

  clearAndAppend(
    dialog,
    el("div", { class: "modal-header" }, el("strong", { id: "action-dialog-title" }, "Provision New Scientific Community"), closeDialogBtn(dialog)),
    el(
      "div",
      { class: "modal-body stack" },
      labeledField("Slug (kebab-case)", slug),
      labeledField("Display Name", name),
      labeledField("Description", desc),
      labeledField("Accent Color", accent),
      labeledField("Default Review Quorum", quorum),
      el(
        "button",
        {
          class: "btn btn-primary",
          onClick: async () => {
            try {
              await api.createCommunity({
                slug: slug.value.trim(),
                name: name.value.trim(),
                description: desc.value.trim(),
                accent_color: accent.value.trim() || "#00D1FF",
                default_quorum: Number(quorum.value || 3),
              });
              showToast(`Provisioned community '${slug.value}' & its dedicated GitHub repo`);
              dialog.close();
              await refreshCore();
              await renderActiveTab();
            } catch (err) {
              showToast(err.message, "error");
            }
          },
        },
        "Create Community & Provision Repo"
      )
    )
  );
  dialog.showModal();
}

// ---------------------------------------------------------------------------
// Router & Bootstrap
// ---------------------------------------------------------------------------

async function renderActiveTab() {
  document.querySelectorAll(".nav-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === state.tab);
  });
  const root = document.getElementById("workspace-root");
  if (!root) return;
  try {
    if (state.tab === "registry") await renderRegistry(root);
    else if (state.tab === "studio") await renderStudio(root);
    else if (state.tab === "workbench") await renderWorkbench(root);
    else if (state.tab === "governance") await renderGovernance(root);
    else if (state.tab === "future") renderFutureAssets(root);
  } catch (err) {
    clearAndAppend(root, el("div", { class: "panel", style: { color: "#fca5a5" } }, `Error: ${err.message}`));
  }
}

async function bootstrap() {
  initTheme();
  installDialogLightDismissFallback(document.getElementById("asset-dialog"));
  installDialogLightDismissFallback(document.getElementById("action-dialog"));

  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.tab = btn.dataset.tab;
      renderActiveTab();
    });
  });

  await refreshCore();
  await renderActiveTab();
}

bootstrap();
