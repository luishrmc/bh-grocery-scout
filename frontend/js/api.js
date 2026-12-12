/**
 * Relative /api/... fetch client for BH Grocery Scout.
 */

export class ApiError extends Error {
    constructor(message, status, detail = null) {
        super(message);
        this.name = "ApiError";
        this.status = status;
        this.detail = detail;
    }
}

/**
 * Execute a relative /api/... request and parse JSON (or null on 204).
 * Supports `options.signal` (AbortSignal) forwarded to `fetch`, allowing
 * AbortError to propagate cleanly without wrapping in ApiError.
 * @param {string} path
 * @param {RequestInit & { signal?: AbortSignal }} [options]
 * @returns {Promise<any>}
 */
export async function apiFetch(path, options = {}) {
    const headers = new Headers(options.headers || {});
    if (options.body && !headers.has("Content-Type")) {
        headers.set("Content-Type", "application/json");
    }

    const response = await fetch(path, {
        ...options,
        headers,
    });

    if (response.status === 204) {
        return null;
    }

    const contentType = response.headers.get("content-type") || "";
    const isJson = contentType.includes("application/json");
    const payload = isJson ? await response.json() : await response.text();

    if (!response.ok) {
        const detail =
            payload && typeof payload === "object" && "detail" in payload
                ? payload.detail
                : payload;
        const message =
            typeof detail === "string" && detail.trim()
                ? detail
                : `Request failed with HTTP ${response.status}`;
        throw new ApiError(message, response.status, detail);
    }

    return payload;
}

export async function getHealth() {
    return apiFetch("/api/health");
}

export async function getSessions() {
    return apiFetch("/api/stores/sessions");
}

export async function updateSession(storeSlug, payload) {
    return apiFetch(`/api/stores/sessions/${encodeURIComponent(storeSlug)}`, {
        method: "PUT",
        body: JSON.stringify(payload),
    });
}

export async function searchProducts(
    { q, cep = "31270110", stores = [], limit = 10, inStoreOnly = false, refresh = false },
    { signal } = {}
) {
    const params = new URLSearchParams();
    params.set("q", q);
    if (cep) params.set("cep", cep);
    if (Array.isArray(stores) && stores.length > 0) {
        params.set("stores", stores.join(","));
    }
    params.set("limit", String(limit));
    params.set("in_store_only", inStoreOnly ? "true" : "false");
    if (refresh) {
        params.set("refresh", "true");
    }
    return apiFetch(`/api/search?${params.toString()}`, signal ? { signal } : {});
}

export async function pinWatchlistSku(payload) {
    return apiFetch("/api/watchlist/pin", {
        method: "POST",
        body: JSON.stringify(payload),
    });
}

export async function getWatchlistCompare(days = 30) {
    return apiFetch(`/api/watchlist/compare?days=${encodeURIComponent(String(days))}`);
}

export async function deleteWatchlistProduct(productId) {
    return apiFetch(`/api/watchlist/${encodeURIComponent(String(productId))}`, {
        method: "DELETE",
    });
}

export async function getProductHistory(productId, days = 30) {
    return apiFetch(
        `/api/products/${encodeURIComponent(String(productId))}/history?days=${encodeURIComponent(String(days))}`
    );
}

export async function triggerScrape(skipIfLocked = false) {
    const flag = skipIfLocked ? "true" : "false";
    return apiFetch(`/api/scrape/run?skip_if_locked=${flag}`, {
        method: "POST",
    });
}

export async function simulateCart({ items, inStoreOnly = false, useWholesale = true }) {
    return apiFetch("/api/cart/simulate", {
        method: "POST",
        body: JSON.stringify({
            items,
            in_store_only: Boolean(inStoreOnly),
            use_wholesale: Boolean(useWholesale),
        }),
    });
}
