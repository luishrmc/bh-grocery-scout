/**
 * Accessible custom --scout-* ARIA combobox/listbox dropdown component.
 */

import { escapeHtml } from "./state.js";

let autoIdCounter = 0;
let delegatedDocument = null;

const containerCallbacks = new WeakMap();
const selectToContainer = new WeakMap();
const containerRefs = new Set();
const boundContainers = new WeakSet();
const handledEvents = new WeakSet();

function toDataAttrName(key) {
    const raw = String(key || "");
    if (raw.startsWith("data-")) {
        return raw;
    }
    return `data-${raw.replace(/[A-Z]/g, (ch) => `-${ch.toLowerCase()}`)}`;
}

function getTrigger(selectEl) {
    return selectEl?.querySelector?.('[role="combobox"], .scout-select-trigger') ?? null;
}

function getMenu(selectEl) {
    return selectEl?.querySelector?.('[role="listbox"], .scout-select-menu') ?? null;
}

function getOptions(selectEl) {
    return Array.from(selectEl?.querySelectorAll?.('[role="option"], .scout-select-option') || []);
}

function getLabelEl(selectEl) {
    return selectEl?.querySelector?.(".scout-select-label") ?? null;
}

function getOptionValue(optionEl) {
    return optionEl?.dataset?.optionValue ?? optionEl?.getAttribute?.("data-option-value") ?? "";
}

function isSelectOpen(selectEl) {
    const trigger = getTrigger(selectEl);
    if (trigger && typeof trigger.getAttribute === "function") {
        const expanded = trigger.getAttribute("aria-expanded");
        if (expanded === "true") return true;
        if (expanded === "false") {
            const menu = getMenu(selectEl);
            return Boolean(menu && menu.classList && !menu.classList.contains("hidden"));
        }
    }
    const menu = getMenu(selectEl);
    return Boolean(menu && menu.classList && !menu.classList.contains("hidden"));
}

function isSelectDisabled(selectEl) {
    if (selectEl?.dataset?.disabled === "true") return true;
    const trigger = getTrigger(selectEl);
    return Boolean(trigger?.disabled);
}

function setActiveOption(selectEl, optionEl) {
    const trigger = getTrigger(selectEl);
    const options = getOptions(selectEl);
    for (const opt of options) {
        const active = opt === optionEl;
        if (opt.dataset) {
            opt.dataset.active = active ? "true" : "false";
        }
        opt.setAttribute?.("data-active", active ? "true" : "false");
    }
    if (trigger) {
        const activeId = optionEl?.id || optionEl?.getAttribute?.("id");
        if (activeId) {
            trigger.setAttribute?.("aria-activedescendant", activeId);
        } else {
            trigger.removeAttribute?.("aria-activedescendant");
        }
    }
    if (optionEl && typeof optionEl.scrollIntoView === "function") {
        optionEl.scrollIntoView({ block: "nearest" });
    }
}

function notifyContainerCallbacks(selectEl, detail) {
    const notified = new Set();
    const directContainer = selectToContainer.get(selectEl);
    if (directContainer) {
        const directCb = containerCallbacks.get(directContainer);
        if (directCb) {
            notified.add(directCb);
            directCb(detail);
        }
    }

    let curr = selectEl;
    while (curr) {
        const cb = containerCallbacks.get(curr);
        if (cb && !notified.has(cb)) {
            notified.add(cb);
            cb(detail);
        }
        curr = curr.parentElement || curr.parentNode || null;
    }

    for (const ref of Array.from(containerRefs)) {
        const containerEl = ref.deref();
        if (!containerEl) {
            containerRefs.delete(ref);
            continue;
        }
        const cb = containerCallbacks.get(containerEl);
        if (!cb || notified.has(cb)) continue;
        if (
            containerEl === selectEl ||
            (typeof containerEl.contains === "function" && containerEl.contains(selectEl))
        ) {
            notified.add(cb);
            cb(detail);
        }
    }
}

export function renderSelectHtml({
    id = "",
    name = "",
    value = "",
    options = [],
    placeholder = "Select...",
    ariaLabel = "",
    dataAttrs = {},
    className = "",
    compact = false,
    disabled = false,
} = {}) {
    const normalizedOptions = (Array.isArray(options) ? options : []).map((opt) => {
        if (typeof opt === "string") {
            return { value: opt, label: opt };
        }
        const optValue = String(opt?.value ?? "");
        const optLabel = String(opt?.label ?? optValue);
        return { value: optValue, label: optLabel };
    });

    const targetValue = String(value ?? "");
    const matched = normalizedOptions.find((opt) => opt.value === targetValue) || null;
    const selectedValue = matched ? matched.value : targetValue;
    const selectedLabel = matched ? matched.label : placeholder;
    const listboxId = id ? `${id}-listbox` : `scout-select-listbox-${++autoIdCounter}`;
    const effectiveAriaLabel = ariaLabel || placeholder;

    const rootClasses = ["scout-select", compact ? "scout-select--compact" : "", className]
        .filter(Boolean)
        .join(" ");

    const extraAttrs = Object.entries(dataAttrs || {})
        .filter(([, v]) => v !== undefined && v !== null)
        .map(([k, v]) => ` ${escapeHtml(toDataAttrName(k))}="${escapeHtml(String(v))}"`)
        .join("");

    const optionsHtml = normalizedOptions
        .map((opt, idx) => {
            const isSelected = Boolean(matched && opt.value === matched.value);
            return `<li id="${escapeHtml(listboxId)}-opt-${idx}" role="option" class="scout-select-option" data-option-value="${escapeHtml(opt.value)}" aria-selected="${isSelected ? "true" : "false"}" data-active="${isSelected ? "true" : "false"}" tabindex="-1">${escapeHtml(opt.label)}</li>`;
        })
        .join("");

    return `
        <div ${id ? `id="${escapeHtml(id)}" ` : ""}class="${escapeHtml(rootClasses)}" data-scout-select="true" data-value="${escapeHtml(selectedValue)}" data-name="${escapeHtml(name)}"${disabled ? ' data-disabled="true"' : ""}${extraAttrs}>
            <button
                type="button"
                role="combobox"
                aria-haspopup="listbox"
                aria-expanded="false"
                aria-controls="${escapeHtml(listboxId)}"
                aria-label="${escapeHtml(effectiveAriaLabel)}"
                class="scout-select-trigger"${disabled ? " disabled" : ""}
            >
                <span class="scout-select-label">${escapeHtml(selectedLabel)}</span>
                <span class="scout-select-chevron" aria-hidden="true">&#9662;</span>
            </button>
            <ul id="${escapeHtml(listboxId)}" role="listbox" tabindex="-1" aria-label="${escapeHtml(effectiveAriaLabel)}" class="scout-select-menu hidden">
                ${optionsHtml}
            </ul>
        </div>
    `.trim();
}

export function getSelectValue(selectEl) {
    return selectEl?.dataset?.value ?? selectEl?.getAttribute?.("data-value") ?? "";
}

export function setSelectValue(selectEl, value, { silent = false } = {}) {
    if (!selectEl) return false;
    const nextValue = String(value ?? "");
    const options = getOptions(selectEl);
    const matched = options.find((opt) => getOptionValue(opt) === nextValue);
    if (!matched) {
        return false;
    }

    const label = matched.textContent ?? "";
    if (!selectEl.dataset) {
        selectEl.dataset = {};
    }
    selectEl.dataset.value = nextValue;
    selectEl.setAttribute?.("data-value", nextValue);

    const labelEl = getLabelEl(selectEl);
    if (labelEl) {
        labelEl.textContent = label;
    }

    for (const opt of options) {
        const isSel = opt === matched;
        opt.setAttribute?.("aria-selected", isSel ? "true" : "false");
        if (opt.dataset) {
            opt.dataset.active = isSel ? "true" : "false";
        }
        opt.setAttribute?.("data-active", isSel ? "true" : "false");
    }

    if (!silent) {
        const name = selectEl.dataset?.name ?? selectEl.getAttribute?.("data-name") ?? "";
        const detail = { value: nextValue, label, name, selectEl };
        notifyContainerCallbacks(selectEl, detail);
        if (typeof selectEl.dispatchEvent === "function") {
            const eventObj =
                typeof CustomEvent === "function"
                    ? new CustomEvent("scout-select-change", { bubbles: true, detail })
                    : { type: "scout-select-change", bubbles: true, detail, target: selectEl };
            selectEl.dispatchEvent(eventObj);
        }
    }

    return true;
}

export function closeSelect(selectEl, { focusTrigger = false } = {}) {
    if (!selectEl) return;
    const trigger = getTrigger(selectEl);
    const menu = getMenu(selectEl);
    if (trigger) {
        trigger.setAttribute?.("aria-expanded", "false");
        trigger.removeAttribute?.("aria-activedescendant");
    }
    if (menu) {
        menu.classList?.add("hidden");
    }
    if (focusTrigger && trigger && typeof trigger.focus === "function") {
        trigger.focus();
    }
}

export function closeAllSelects(exceptEl = null) {
    if (typeof document === "undefined" || typeof document.querySelectorAll !== "function") {
        return;
    }
    for (const el of document.querySelectorAll('[data-scout-select="true"]')) {
        if (el !== exceptEl) {
            closeSelect(el);
        }
    }
}

export function openSelect(selectEl) {
    if (!selectEl || isSelectDisabled(selectEl)) return;
    closeAllSelects(selectEl);
    const trigger = getTrigger(selectEl);
    const menu = getMenu(selectEl);
    if (trigger) {
        trigger.setAttribute?.("aria-expanded", "true");
    }
    if (menu) {
        menu.classList?.remove("hidden");
    }
    const options = getOptions(selectEl);
    if (options.length > 0) {
        const currentValue = getSelectValue(selectEl);
        const selectedOpt =
            options.find((opt) => opt.getAttribute?.("aria-selected") === "true") ||
            options.find((opt) => getOptionValue(opt) === currentValue) ||
            options[0];
        setActiveOption(selectEl, selectedOpt);
    }
}

export function handleSelectKeydown(selectEl, event) {
    if (!selectEl || isSelectDisabled(selectEl) || !event) return;
    const key = event.key || "";
    const code = event.code || "";
    const isSpace = key === " " || key === "Spacebar" || code === "Space";
    const options = getOptions(selectEl);

    if (!isSelectOpen(selectEl)) {
        if (key === "ArrowDown" || key === "ArrowUp" || key === "Enter" || isSpace) {
            event.preventDefault?.();
            openSelect(selectEl);
            if (key === "ArrowUp" && options.length > 0) {
                const hasSelected = options.some((opt) => opt.getAttribute?.("aria-selected") === "true");
                if (!hasSelected) {
                    setActiveOption(selectEl, options[options.length - 1]);
                }
            }
        }
        return;
    }

    let activeIdx = options.findIndex(
        (opt) => (opt.dataset?.active ?? opt.getAttribute?.("data-active")) === "true"
    );
    if (activeIdx < 0) {
        activeIdx = options.findIndex((opt) => opt.getAttribute?.("aria-selected") === "true");
    }

    if (key === "ArrowDown") {
        event.preventDefault?.();
        if (options.length > 0) {
            const nextIdx = activeIdx < 0 ? 0 : Math.min(options.length - 1, activeIdx + 1);
            setActiveOption(selectEl, options[nextIdx]);
        }
    } else if (key === "ArrowUp") {
        event.preventDefault?.();
        if (options.length > 0) {
            const prevIdx = activeIdx < 0 ? options.length - 1 : Math.max(0, activeIdx - 1);
            setActiveOption(selectEl, options[prevIdx]);
        }
    } else if (key === "Home") {
        event.preventDefault?.();
        if (options.length > 0) {
            setActiveOption(selectEl, options[0]);
        }
    } else if (key === "End") {
        event.preventDefault?.();
        if (options.length > 0) {
            setActiveOption(selectEl, options[options.length - 1]);
        }
    } else if (key === "Enter" || isSpace) {
        event.preventDefault?.();
        const chosen = options[activeIdx >= 0 ? activeIdx : 0];
        if (chosen) {
            const nextVal = getOptionValue(chosen);
            if (nextVal !== getSelectValue(selectEl)) {
                setSelectValue(selectEl, nextVal);
            }
        }
        closeSelect(selectEl, { focusTrigger: true });
    } else if (key === "Escape") {
        event.preventDefault?.();
        event.stopPropagation?.();
        closeSelect(selectEl, { focusTrigger: true });
    } else if (key === "Tab") {
        closeSelect(selectEl, { focusTrigger: false });
    }
}

function handleSelectClick(event, { allowCloseOutside = false } = {}) {
    if (!event || handledEvents.has(event)) return;
    const target = event.target;
    const selectEl = target?.closest?.('[data-scout-select="true"]') ?? null;
    const optionEl = target?.closest?.('[role="option"], .scout-select-option') ?? null;
    const triggerEl = target?.closest?.('[role="combobox"], .scout-select-trigger') ?? null;

    if (selectEl && optionEl) {
        handledEvents.add(event);
        if (isSelectDisabled(selectEl)) return;
        const nextVal = getOptionValue(optionEl);
        if (nextVal !== getSelectValue(selectEl)) {
            setSelectValue(selectEl, nextVal);
        }
        closeSelect(selectEl, { focusTrigger: true });
        return;
    }

    if (selectEl && triggerEl) {
        handledEvents.add(event);
        if (isSelectDisabled(selectEl)) return;
        if (isSelectOpen(selectEl)) {
            closeSelect(selectEl);
        } else {
            openSelect(selectEl);
        }
        return;
    }

    if (allowCloseOutside && !selectEl) {
        closeAllSelects(null);
    }
}

export function attachSelectContainer(containerEl, onChange) {
    if (!containerEl) return () => {};

    if (typeof onChange === "function") {
        containerCallbacks.set(containerEl, onChange);
        if (typeof WeakRef === "function") {
            containerRefs.add(new WeakRef(containerEl));
        }
    }

    if (!boundContainers.has(containerEl) && typeof containerEl.addEventListener === "function") {
        boundContainers.add(containerEl);
        containerEl.addEventListener("click", (ev) => handleSelectClick(ev, { allowCloseOutside: false }));
        containerEl.addEventListener("keydown", (ev) => {
            if (!ev || handledEvents.has(ev)) return;
            const sel = ev.target?.closest?.('[data-scout-select="true"]') ?? null;
            if (!sel) return;
            handledEvents.add(ev);
            handleSelectKeydown(sel, ev);
        });
    }

    return () => {
        containerCallbacks.delete(containerEl);
    };
}

export function mountSelect(containerEl, config, onChange) {
    if (!containerEl) return null;
    containerEl.innerHTML = renderSelectHtml(config);
    const selectEl =
        containerEl.querySelector?.('[data-scout-select="true"]') ?? containerEl.firstElementChild ?? null;
    if (selectEl) {
        selectToContainer.set(selectEl, containerEl);
    }
    if (onChange) {
        attachSelectContainer(containerEl, onChange);
    }
    return selectEl;
}

export function initSelectDelegation() {
    if (typeof document === "undefined" || typeof document.addEventListener !== "function") {
        return;
    }
    if (delegatedDocument === document) {
        return;
    }
    delegatedDocument = document;

    document.addEventListener("click", (event) => handleSelectClick(event, { allowCloseOutside: true }));
    document.addEventListener("keydown", (event) => {
        if (!event || handledEvents.has(event)) return;
        const selectEl = event.target?.closest?.('[data-scout-select="true"]') ?? null;
        if (!selectEl) return;
        handledEvents.add(event);
        handleSelectKeydown(selectEl, event);
    });
}
