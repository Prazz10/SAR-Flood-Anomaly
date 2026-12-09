// Cross-window synchronization via BroadcastChannel + localStorage fallback.
const CHANNEL_NAME = "tfam_sync_v1";
const STORAGE_KEY = "tfam_shared_state_v1";

const DEFAULT_STATE = {
  region: "cordoba",
  date: "2026-02-02",
  pixel: null, // { lat, lon, row, col }
};

export function getSharedState() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (raw) return { ...DEFAULT_STATE, ...JSON.parse(raw) };
  } catch (_) {}
  return { ...DEFAULT_STATE };
}

export function saveSharedState(patch) {
  const next = { ...getSharedState(), ...patch };
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(next));
  } catch (_) {}
  return next;
}

export function createSyncClient(onUpdate) {
  const channel = "BroadcastChannel" in window ? new BroadcastChannel(CHANNEL_NAME) : null;

  if (channel) {
    channel.onmessage = (ev) => {
      if (ev.data && ev.data.type === "STATE_UPDATE") {
        onUpdate(ev.data.state, ev.data.source);
      }
    };
  }

  window.addEventListener("storage", (ev) => {
    if (ev.key === STORAGE_KEY && ev.newValue) {
      try {
        onUpdate(JSON.parse(ev.newValue), "storage");
      } catch (_) {}
    }
  });

  function broadcast(patch, source = "window") {
    const state = saveSharedState(patch);
    if (channel) {
      channel.postMessage({ type: "STATE_UPDATE", state, source });
    }
    return state;
  }

  return {
    getState: getSharedState,
    setRegion(region, defaultDate = null) {
      const patch = { region, pixel: null };
      if (defaultDate) patch.date = defaultDate;
      return broadcast(patch, "region");
    },
    setDate(date) {
      return broadcast({ date }, "date");
    },
    setPixel(pixel) {
      return broadcast({ pixel }, "pixel");
    },
  };
}

export function markIframeContext() {
  if (window.self !== window.top) {
    document.documentElement.classList.add("in-iframe");
  }
}
