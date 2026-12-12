/**
 * Shared reactive state store and XSS-safe formatting helpers.
 */

const state = {
    cep: "31270110",
    stores: [],
    sessions: [],
    search: {
        cep: "31270110",
        query: "",
        selectedStores: [],
        inStoreOnly: false,
        loading: false,
        error: null,
        results: [],
        storeErrors: [],
        total: 0,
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
        loading: false,
        error: null,
        simulation: null,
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

export function refreshIcons() {
    if (typeof window !== "undefined" && window.lucide && typeof window.lucide.createIcons === "function") {
        window.lucide.createIcons();
    }
}
