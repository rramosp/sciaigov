/** Typed REST API client for SciAIGov backend endpoints. */

async function request(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (options.body && typeof options.body !== "string") {
    headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(options.body);
  }
  const resp = await fetch(path, { credentials: "same-origin", ...options, headers });
  const text = await resp.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = text;
  }
  if (!resp.ok) {
    const detail =
      data && typeof data === "object"
        ? typeof data.detail === "string"
          ? data.detail
          : JSON.stringify(data.detail || data)
        : text || `HTTP ${resp.status}`;
    throw new Error(detail);
  }
  return data;
}

export const api = {
  // Auth & Personas
  getMe: () => request("/api/auth/me"),
  listPersonas: () => request("/api/auth/personas"),
  switchPersona: (userId) => request("/api/auth/persona-switch", { method: "POST", body: { user_id: userId } }),
  listTokens: () => request("/api/auth/tokens"),
  createToken: (body) => request("/api/auth/tokens", { method: "POST", body }),
  revokeToken: (tokenId) => request(`/api/auth/tokens/${encodeURIComponent(tokenId)}`, { method: "DELETE" }),

  // Communities & RBAC
  listCommunities: () => request("/api/v1/communities"),
  createCommunity: (body) => request("/api/v1/communities", { method: "POST", body }),
  listMembers: (slug) => request(`/api/v1/communities/${encodeURIComponent(slug)}/members`),
  updateMemberRole: (slug, body) =>
    request(`/api/v1/communities/${encodeURIComponent(slug)}/members`, { method: "POST", body }),
  listUsers: () => request("/api/v1/users"),

  // Policies
  getFloorPolicies: () => request("/api/v1/policies/floor"),
  getCommunityPolicies: (slug) => request(`/api/v1/communities/${encodeURIComponent(slug)}/policies`),
  updateCommunityPolicy: (slug, body) =>
    request(`/api/v1/communities/${encodeURIComponent(slug)}/policies`, { method: "PUT", body }),

  // Assets & Lifecycle
  listAssets: (params = {}) => {
    const qs = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) {
      if (v !== null && v !== undefined && v !== "") qs.set(k, String(v));
    }
    return request(`/api/v1/assets${qs.toString() ? `?${qs}` : ""}`);
  },
  getAssetDetail: (slug, kind, assetId, version = null) =>
    request(
      `/api/v1/communities/${encodeURIComponent(slug)}/assets/${encodeURIComponent(kind)}/${encodeURIComponent(assetId)}` +
        (version ? `?version=${encodeURIComponent(version)}` : "")
    ),
  saveAsset: (slug, kind, assetId, body) =>
    request(
      `/api/v1/communities/${encodeURIComponent(slug)}/assets/${encodeURIComponent(kind)}/${encodeURIComponent(assetId)}/save`,
      { method: "POST", body }
    ),
  submitDraft: (slug, kind, assetId, body) =>
    request(
      `/api/v1/communities/${encodeURIComponent(slug)}/assets/${encodeURIComponent(kind)}/${encodeURIComponent(assetId)}/submit-draft`,
      { method: "POST", body }
    ),
  requestReview: (slug, kind, assetId, body) =>
    request(
      `/api/v1/communities/${encodeURIComponent(slug)}/assets/${encodeURIComponent(kind)}/${encodeURIComponent(assetId)}/request-review`,
      { method: "POST", body }
    ),
  promotePublic: (slug, kind, assetId, body) =>
    request(
      `/api/v1/communities/${encodeURIComponent(slug)}/assets/${encodeURIComponent(kind)}/${encodeURIComponent(assetId)}/promote-public`,
      { method: "POST", body }
    ),
  completePromotion: (slug, kind, assetId, body) =>
    request(
      `/api/v1/communities/${encodeURIComponent(slug)}/assets/${encodeURIComponent(kind)}/${encodeURIComponent(assetId)}/complete-promotion`,
      { method: "POST", body }
    ),
  deprecateAsset: (slug, kind, assetId, body) =>
    request(
      `/api/v1/communities/${encodeURIComponent(slug)}/assets/${encodeURIComponent(kind)}/${encodeURIComponent(assetId)}/deprecate`,
      { method: "POST", body }
    ),
  retireAsset: (slug, kind, assetId, body) =>
    request(
      `/api/v1/communities/${encodeURIComponent(slug)}/assets/${encodeURIComponent(kind)}/${encodeURIComponent(assetId)}/retire`,
      { method: "POST", body }
    ),

  // PR Workbench
  listPRs: (slug, prState = "open") =>
    request(`/api/v1/communities/${encodeURIComponent(slug)}/prs?state=${encodeURIComponent(prState)}`),
  getPRDetail: (slug, prNumber) =>
    request(`/api/v1/communities/${encodeURIComponent(slug)}/prs/${prNumber}`),
  submitPRReview: (slug, prNumber, body) =>
    request(`/api/v1/communities/${encodeURIComponent(slug)}/prs/${prNumber}/reviews`, {
      method: "POST",
      body,
    }),

  // Audit & Telemetry
  listAudit: (community = null) =>
    request(`/api/v1/audit${community ? `?community=${encodeURIComponent(community)}` : ""}`),
  getTelemetry: (community = null) =>
    request(`/api/v1/telemetry${community ? `?community=${encodeURIComponent(community)}` : ""}`),
};
