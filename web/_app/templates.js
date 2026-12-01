/** Guided asset file templates & one-click AI Agent integration snippets. */

export function generateAssetTemplates({ community, kind, id, version, title, summary, license, authorName, authorId }) {
  const safeId = id || "my-science-asset";
  const safeVer = version || "0.1.0";
  const safeTitle = title || "New Scientific AI Asset";
  const safeSummary = summary || "Scientific AI asset governed under community peer-review workflows.";
  const entrypointMap = { mcp_server: "server.json", skill: "SKILL.md", sandbox: "Dockerfile" };

  const assetYaml = [
    "apiVersion: sciaigov.fdl.ai/v1alpha1",
    `kind: ${kind}`,
    `id: ${safeId}`,
    `community: ${community}`,
    `version: ${safeVer}`,
    "maturity: UNDER_DEVELOPMENT",
    `title: ${safeTitle}`,
    `summary: ${safeSummary}`,
    `license: ${license || "Apache-2.0"}`,
    "authors:",
    `  - name: ${authorName || "Science Developer"}`,
    ...(authorId ? [`    user_id: ${authorId}`] : []),
    "maintainers:",
    ...(authorId ? [`  - ${authorId}`] : ["  - usr_dev_alice"]),
    "tags:",
    `  - ${community}`,
    `  - ${kind}`,
    "dependencies: []",
    "storage_refs: []",
    "entrypoint:",
    `  manifest: ${entrypointMap[kind] || "README.md"}`,
    "",
  ].join("\n");

  if (kind === "mcp_server") {
    const serverJson = JSON.stringify(
      {
        $schema: "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json",
        name: `ai.fdl.${community}/${safeId}`,
        title: safeTitle,
        description: safeSummary,
        version: safeVer,
        remotes: [
          {
            type: "streamable-http",
            url: `https://mcp.${community}.example.org/${safeId}/v1`,
          },
        ],
        _meta: {
          "ai.fdl.sciaigov": {
            community,
            deploymentMode: "external_remote",
          },
        },
      },
      null,
      2
    );
    return {
      "asset.yaml": assetYaml,
      "server.json": serverJson,
      "README.md": `# ${safeTitle}\n\n${safeSummary}\n\n## Usage\nConnect via Official MCP Registry or copy the client config snippet from SciAIGov.\n`,
    };
  }

  if (kind === "skill") {
    const skillMd = [
      "---",
      `name: ${safeId}`,
      `description: ${safeSummary} Use when performing ${community} workflows related to ${safeId}.`,
      `license: ${license || "Apache-2.0"}`,
      "compatibility: Requires Python 3.12+",
      "---",
      "",
      `# ${safeTitle}`,
      "",
      "## Procedure",
      "1. Validate input scientific telemetry.",
      "2. Run `scripts/run_analysis.py` to compute standardized outputs.",
      "3. Report metrics with uncertainty bounds and provenance metadata.",
      "",
    ].join("\n");
    return {
      "asset.yaml": assetYaml,
      "SKILL.md": skillMd,
      "scripts/run_analysis.py": '"""Helper script for agent skill execution."""\n\ndef compute(value: float) -> dict[str, float]:\n    return {"input": value, "normalized": round(value * 1.0, 4)}\n',
    };
  }

  // sandbox
  const sandboxYaml = [
    "base_image_digest: sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
    "architectures:",
    "  - linux/amd64",
    "runtime_user: scientist",
    "resources:",
    "  cpu_min: 2",
    "  memory_gb_min: 8",
    "  gpu_required: false",
    "hpc_compatibility:",
    "  apptainer_compatible: true",
    "  writable_tmp_only: true",
    "network_policy: restricted_egress",
    "",
  ].join("\n");

  const dockerfile = [
    "FROM python:3.12-slim@sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
    "RUN useradd -m -u 10001 scientist",
    "WORKDIR /workspace",
    "RUN pip install --no-cache-dir numpy==2.1.3 scipy==1.14.1",
    "USER scientist",
    'CMD ["python3"]',
    "",
  ].join("\n");

  return {
    "asset.yaml": assetYaml,
    "sandbox.yaml": sandboxYaml,
    Dockerfile: dockerfile,
    "README.md": `# ${safeTitle}\n\n${safeSummary}\n\nBuild directly from the SciAIGov context tarball URL.\n`,
  };
}

export function buildAgentSnippets(origin, asset, files, refMode) {
  const channel = asset.branch_name === "public" ? "public" : "community";
  const ref = refMode === "pinned" ? `v${asset.version}` : channel;
  const base = `${origin}/assets/${asset.community_slug}/${asset.kind}/${asset.asset_id}@${ref}`;
  const needsAuth = asset.maturity !== "PUBLIC" && !(asset.maturity === "DEPRECATED" && asset.branch_name === "public");
  const authHeader = needsAuth ? ' -H "Authorization: Bearer $SCIAIGOV_TOKEN"' : "";

  if (asset.kind === "mcp_server") {
    let srv = {};
    try {
      srv = JSON.parse(files["server.json"] || "{}");
    } catch {
      srv = asset.manifest || {};
    }
    const remotes = srv.remotes || [];
    const packages = srv.packages || [];
    let entry = {};
    if (remotes.length > 0) {
      entry = { type: remotes[0].type || "streamable-http", url: remotes[0].url };
    } else if (packages.length > 0) {
      const p = packages[0];
      entry = {
        command: p.runtimeHint || (p.registryType === "pypi" ? "uvx" : "npx"),
        args: [p.version ? `${p.identifier}==${p.version}` : p.identifier],
      };
    }
    return [
      {
        label: "Canonical server.json URL",
        code: `${base}/server.json`,
      },
      {
        label: "Claude Code / Cursor / Gemini CLI (mcpServers)",
        code: JSON.stringify({ mcpServers: { [asset.asset_id]: entry } }, null, 2),
      },
      {
        label: "VS Code (.vscode/mcp.json)",
        code: JSON.stringify({ servers: { [asset.asset_id]: entry } }, null, 2),
      },
      {
        label: "Official MCP Registry v0.1 API Discovery",
        code: `curl -sS "${origin}/api/communities/${asset.community_slug}/mcp/v0.1/servers?maturity=${channel}"${authHeader}`,
      },
    ];
  }

  if (asset.kind === "skill") {
    return [
      {
        label: "Direct SKILL.md URL (agentskills.io)",
        code: `${base}/SKILL.md`,
      },
      {
        label: "Install Skill Bundle into Local Agent (.agents/skills/)",
        code: `mkdir -p .agents/skills && curl -fsSL${authHeader} "${base}/bundle.tar.gz" | tar -xz -C .agents/skills`,
      },
      {
        label: "Progressive Disclosure Community Skill Index",
        code: `curl -sS${authHeader} "${origin}/assets/${asset.community_slug}/skill/index.json?maturity=${channel}"`,
      },
      {
        label: "File Manifest with SHA-256 Checksums",
        code: `${base}/manifest.json`,
      },
    ];
  }

  // sandbox
  return [
    {
      label: "Direct Dockerfile URL",
      code: `${base}/Dockerfile`,
    },
    {
      label: "Build Container Directly from SciAIGov Context URL",
      code: needsAuth
        ? `curl -fsSL${authHeader} "${base}/context.tar.gz" | docker build -t ${asset.asset_id}:${asset.version} -`
        : `docker build -t ${asset.asset_id}:${asset.version} "${base}/context.tar.gz"`,
    },
    {
      label: "Structured Resource & HPC Profile (sandbox.yaml)",
      code: `${base}/sandbox.yaml`,
    },
  ];
}
