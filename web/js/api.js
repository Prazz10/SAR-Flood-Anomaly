// Thin fetch wrappers for the TFAM FastAPI endpoints.

export async function apiGet(path) {
  const res = await fetch(path);
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      if (body.detail) detail = body.detail;
    } catch (_) {}
    const err = new Error(detail);
    err.status = res.status;
    throw err;
  }
  return res.json();
}

export async function apiPost(path, payload = {}) {
  const res = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      if (body.detail) detail = body.detail;
    } catch (_) {}
    const err = new Error(detail);
    err.status = res.status;
    throw err;
  }
  return res.json();
}

export function renderClassifierBanner(containerEl, classifierUsed) {
  if (!containerEl) return;
  if (classifierUsed === "fallback") {
    containerEl.className = "banner banner-warn";
    containerEl.innerHTML =
      '<span>Fallback classifier (not TabPFN) — HistGradientBoostingClassifier active because TabPFN weights (<code>Prior-Labs/tabpfn_3_5</code>) are unavailable.</span>' +
      '<span class="chip chip-warn mono">classifier_used: fallback</span>';
    containerEl.classList.remove("hidden");
  } else if (classifierUsed === "tabpfn") {
    containerEl.className = "banner";
    containerEl.innerHTML =
      '<span>TabPFN pretrained in-context classifier active (<code>n_estimators=8, random_state=0, cpu</code>, Guangxi 83-point context).</span>' +
      '<span class="chip chip-ok mono">classifier_used: tabpfn</span>';
    containerEl.classList.remove("hidden");
  } else {
    containerEl.classList.add("hidden");
  }
}

export function renderEmptyState(containerEl, title, message, region) {
  containerEl.innerHTML = `
    <div class="empty-state">
      <h3>${title}</h3>
      <p>${message}</p>
      <p class="mono">Missing cached outputs for region "${region}". Open <strong>1. Event Setup</strong> and click <strong>Run Ingestion &amp; Pipeline</strong> (Demo Mode runs offline in under a minute).</p>
    </div>
  `;
}
