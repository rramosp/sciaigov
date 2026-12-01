/** Safe DOM creation, HTML escaping, clipboard & dialog light-dismiss helpers. */

export function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

/**
 * Create a DOM element safely using textContent (never raw unsanitized HTML).
 */
export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") node.className = v;
    else if (k === "style" && typeof v === "object") Object.assign(node.style, v);
    else if (k.startsWith("on") && typeof v === "function") {
      node.addEventListener(k.slice(2).toLowerCase(), v);
    } else if (k === "checked" || k === "disabled" || k === "selected" || k === "hidden" || k === "open") {
      node[k] = Boolean(v);
    } else if (k === "value") {
      node.value = String(v);
    } else {
      node.setAttribute(k, String(v));
    }
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    if (typeof child === "string" || typeof child === "number") {
      node.appendChild(document.createTextNode(String(child)));
    } else {
      node.appendChild(child);
    }
  }
  return node;
}

export function clearAndAppend(container, ...children) {
  container.replaceChildren();
  for (const c of children.flat()) {
    if (c) container.appendChild(c);
  }
}

export function installDialogLightDismissFallback(dialog) {
  if ("closedBy" in HTMLDialogElement.prototype) return;
  dialog.addEventListener("click", (event) => {
    if (event.target !== dialog) return;
    const rect = dialog.getBoundingClientRect();
    const inside =
      rect.top <= event.clientY &&
      event.clientY <= rect.top + rect.height &&
      rect.left <= event.clientX &&
      event.clientX <= rect.left + rect.width;
    if (!inside) dialog.close();
  });
}

export function showToast(message, type = "info") {
  const container = document.getElementById("toast-container");
  if (!container) return;
  const t = el("div", { class: `toast ${type === "error" ? "error" : ""}` }, message);
  container.appendChild(t);
  setTimeout(() => t.remove(), 4200);
}

export async function copyToClipboard(text, label = "Copied to clipboard") {
  try {
    await navigator.clipboard.writeText(text);
    showToast(label);
  } catch {
    showToast("Copy failed — select and copy manually", "error");
  }
}

export function maturityBadge(maturity) {
  const m = String(maturity || "UNDER_DEVELOPMENT");
  return el("span", { class: `badge badge-${m.toLowerCase()}` }, m);
}

export function kindLabel(kind) {
  const labels = {
    mcp_server: "MCP Server",
    skill: "Agent Skill",
    sandbox: "Execution Sandbox",
  };
  return labels[kind] || kind;
}
