/**
 * Shared reactive state store and XSS-safe formatting helpers.
 */

export const AISLE_CATEGORIES = [
    "Mercearia & Grãos",
    "Açougue & Peixaria",
    "Frios & Laticínios",
    "Hortifrúti",
    "Padaria & Matinais",
    "Bebidas",
    "Limpeza",
    "Higiene & Perfumaria",
];

const state = {
    cep: "31270110",
    settings: {
        home_address: "R. Barão de Nepomuceno, 38, Belo Horizonte - MG",
        cep: "31270110",
        home_lat: -19.8659,
        home_lng: -43.9721,
        transport_cost_per_km: 1.2,
    },
    stores: [],
    sessions: [],
    search: {
        cep: "31270110",
        query: "",
        selectedStores: [],
        inStoreOnly: false,
        sortBy: "in_store_first",
        wholesaleOnly: false,
        textFilter: "",
        lastFetchMeta: null,
        loading: false,
        error: null,
        results: [],
        storeErrors: [],
        total: 0,
    },
    groceryList: {
        items: [],
        loading: false,
        error: null,
        categoryFilter: "all",
        linkingItemId: null,
    },
    compare: {
        loading: false,
        error: null,
        asOfDate: null,
        windowDays: 30,
        stores: [],
        products: [],
    },
    history: {
        open: false,
        loading: false,
        error: null,
        productId: null,
        productName: "",
        days: 30,
        data: null,
    },
    cart: {
        quantities: {},
        inStoreOnly: false,
        useWholesale: true,
        fulfillmentMode: "pickup",
        includeTransportCost: true,
        loading: false,
        error: null,
        simulation: null,
    },
    checklist: {
        storageKey: "bh_scout_checklist_v1",
        checkedKeys: {},
    },
    scraping: false,
    toast: null,
};

const listeners = new Set();

export function getState() {
    return state;
}

export function setState(updater) {
    if (typeof updater === "function") {
        updater(state);
    } else if (updater && typeof updater === "object") {
        Object.assign(state, updater);
    }
    for (const listener of listeners) {
        listener(state);
    }
}

export function subscribe(listener) {
    listeners.add(listener);
    return () => listeners.delete(listener);
}

const brlFormatter = new Intl.NumberFormat("pt-BR", {
    style: "currency",
    currency: "BRL",
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
});

export function formatBrl(value) {
    if (value === null || value === undefined || Number.isNaN(Number(value))) {
        return "—";
    }
    return brlFormatter.format(Number(value));
}

export function formatUnitPrice(unitPrice, unitType) {
    if (unitPrice === null || unitPrice === undefined || !unitType) {
        return "—";
    }
    return `${formatBrl(unitPrice)}/${escapeHtml(unitType)}`;
}

export function normalizeCep(rawCep) {
    return String(rawCep || "").replace(/\D/g, "").slice(0, 8);
}

export function normalizeFilterText(value) {
    return String(value ?? "")
        .normalize("NFD")
        .replace(/[\u0300-\u036f]/g, "")
        .toLowerCase()
        .replace(/\s+/g, " ")
        .trim();
}

export function escapeHtml(value) {
    return String(value ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
}

export function safeHttpUrl(url) {
    if (!url || typeof url !== "string") {
        return null;
    }
    const trimmed = url.trim();
    if (/^https?:\/\//i.test(trimmed)) {
        return trimmed;
    }
    return null;
}

export function renderShelfBadge({ in_stock, in_store_now, shipping_estimate }) {
    if (!in_stock) {
        return '<span class="scout-badge scout-badge-oos">Out of Stock</span>';
    }
    const est = shipping_estimate ? ` · ${escapeHtml(shipping_estimate)}` : "";
    if (in_store_now) {
        return `<span class="scout-badge scout-badge-instore">In Store${est}</span>`;
    }
    return `<span class="scout-badge scout-badge-transfer">Transfer${est}</span>`;
}

export function formatTravelMeta(item) {
    if (!item) return "";
    const dist = item.distance_km;
    const mins = item.drive_minutes;
    if (
        dist === null ||
        dist === undefined ||
        mins === null ||
        mins === undefined ||
        Number.isNaN(Number(dist)) ||
        Number.isNaN(Number(mins))
    ) {
        return "";
    }
    return `${Number(dist).toFixed(1)} km · ~${Math.round(Number(mins))} min`;
}

export function formatHomeOriginLabel(address) {
    const raw = String(address || "").trim();
    if (!raw) {
        return "R. Barão de Nepomuceno, 38";
    }
    const parts = raw
        .split(",")
        .map((part) => part.trim())
        .filter(Boolean);
    if (parts.length >= 2 && /^\d/.test(parts[1])) {
        return `${parts[0]}, ${parts[1]}`;
    }
    return parts[0] || raw;
}

export function loadChecklistChecks() {
    try {
        if (typeof globalThis.localStorage?.getItem !== "function") {
            return { ...state.checklist.checkedKeys };
        }
        const raw = globalThis.localStorage.getItem(state.checklist.storageKey);
        if (raw === null || raw === undefined) {
            return { ...state.checklist.checkedKeys };
        }
        if (!raw) {
            state.checklist.checkedKeys = {};
            return {};
        }
        const parsed = JSON.parse(raw);
        const normalized = {};
        if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
            for (const [key, val] of Object.entries(parsed)) {
                if (val) {
                    normalized[key] = true;
                }
            }
        }
        state.checklist.checkedKeys = normalized;
        return { ...normalized };
    } catch {
        return { ...state.checklist.checkedKeys };
    }
}

export function saveChecklistChecks(checkedKeys = state.checklist.checkedKeys) {
    const normalized = {};
    if (checkedKeys && typeof checkedKeys === "object") {
        for (const [key, val] of Object.entries(checkedKeys)) {
            if (val) {
                normalized[key] = true;
            }
        }
    }
    state.checklist.checkedKeys = normalized;
    try {
        if (typeof globalThis.localStorage?.setItem === "function") {
            globalThis.localStorage.setItem(state.checklist.storageKey, JSON.stringify(normalized));
        }
    } catch {
        // Ignore missing/disabled localStorage in headless DOM mocks
    }
    return { ...normalized };
}

export function localTodayIso() {
    try {
        return new Intl.DateTimeFormat("en-CA", {
            timeZone: "America/Sao_Paulo",
            year: "numeric",
            month: "2-digit",
            day: "2-digit",
        }).format(new Date());
    } catch {
        return new Date().toISOString().slice(0, 10);
    }
}

export function refreshIcons() {
    if (typeof window !== "undefined" && window.lucide && typeof window.lucide.createIcons === "function") {
        window.lucide.createIcons();
    }
}
