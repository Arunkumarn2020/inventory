  "use strict";

  const $ = (id) => document.getElementById(id);
  const manager = document.body.dataset.view === "manager";
  const states = { in: "In stock", low: "Low stock", out: "Out of stock" };
  const qtyFields = { open: "Opening stock", bought: "Purchased", used: "Used" };
  const qtyFormat = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 6 });
  const valueFormat = new Intl.NumberFormat("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const dateFormat = new Intl.DateTimeFormat("en-IN", { dateStyle: "long", timeZone: "UTC" });
  const dateLabel = (date) => dateFormat.format(new Date(date + "T00:00:00Z"));
  const liveUpdates = typeof BroadcastChannel === "function" ? new BroadcastChannel("kitchen-stock:changed") : null;
  const publicRefreshInterval = 2000;

  let currentDay;
  let today;
  let dates = [];
  let catalogCategories = [];
  let idlyWorkbookAvailable = false;
  let view = "stock";
  let statusFilter = "";
  let editingId = "";
  let itemBaseline;
  let writes = Promise.resolve();
  let pending = 0;
  let readSequence = 0;
  let rolloverTimer;
  let rolloverAt;
  let needsReload = false;
  let publicRefreshTimer;
  let refreshingPublic = false;
  let publicRefreshQueued = false;
  let publicDayVersion;
  const isCurrent = () => manager && !needsReload && Boolean(currentDay) && currentDay.date === today;

  function setStatus(message, error = false) {
    $("save-status").textContent = message;
    $("save-status").dataset.error = String(error);
  }

  async function api(path, data, signal) {
    let response;
    try {
      response = await fetch(path, data === undefined ? { signal } : {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": $("logout-form").elements.csrfmiddlewaretoken.value,
        },
        body: JSON.stringify(data),
      });
    } catch {
      throw new Error("Could not reach the server.");
    }
    if (response.status === 401) {
      window.location.assign("/login/");
      throw new Error("Your session has expired. Sign in again.");
    }
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
      const error = new Error(body.error || "The server could not complete this request.");
      if (response.status === 409) {
        needsReload = true;
        $("retry").hidden = false;
        $("retry").textContent = "Open today's inventory";
        clearTimeout(rolloverTimer);
      }
      throw error;
    }
    return body;
  }

  async function refreshPublic() {
    clearTimeout(publicRefreshTimer);
    if (document.hidden) return;
    if (refreshingPublic) {
      publicRefreshQueued = true;
      return;
    }
    refreshingPublic = true;
    try {
      const snapshot = await api("/api/public/day/", undefined, AbortSignal.timeout?.(8000));
      if (!Array.isArray(snapshot.day?.items)) throw new Error("The server could not load stock data.");
      const version = JSON.stringify(snapshot.day);
      if (version !== publicDayVersion) {
        currentDay = snapshot.day;
        today = snapshot.today;
        renderDay();
        publicDayVersion = version;
      }
      $("inventory-content").hidden = false;
      $("load-error").hidden = true;
      $("retry").hidden = true;
      if ($("save-status").textContent) setStatus("");
    } catch (error) {
      if (currentDay) {
        const message = "Connection interrupted. Showing the last update.";
        if ($("save-status").textContent !== message) setStatus(message, true);
      } else {
        $("load-error").textContent = error.message;
        $("load-error").hidden = false;
        $("retry").hidden = false;
        setStatus("Inventory could not load", true);
      }
    } finally {
      refreshingPublic = false;
      const delay = publicRefreshQueued ? 0 : publicRefreshInterval;
      publicRefreshQueued = false;
      if (!document.hidden) publicRefreshTimer = setTimeout(refreshPublic, delay);
    }
  }

  function scheduleRollover(milliseconds) {
    clearTimeout(rolloverTimer);
    rolloverAt = Date.now() + milliseconds;
    rolloverTimer = setTimeout(checkRollover, milliseconds + 300);
  }

  function checkRollover() {
    if (needsReload || !currentDay || Date.now() < rolloverAt) return;
    const dialog = document.querySelector("dialog[open]");
    if (dialog) {
      dialog.addEventListener("close", checkRollover, { once: true });
      return;
    }
    const date = currentDay.date === today ? "" : currentDay.date;
    document.activeElement?.blur();
    loadDay(date);
  }

  async function loadDay(date = "") {
    const sequence = ++readSequence;
    $("inventory-content").inert = true;
    $("day-select").disabled = true;
    $("load-error").hidden = true;
    $("retry").hidden = true;
    try {
      await writes;
      const path = "/api/day/" + (date ? "?date=" + encodeURIComponent(date) : "");
      const snapshot = await api(path);
      if (sequence !== readSequence) return;
      const changedDate = currentDay && currentDay.date !== snapshot.day.date;
      currentDay = snapshot.day;
      today = snapshot.today;
      dates = snapshot.dates;
      catalogCategories = snapshot.categories;
      idlyWorkbookAvailable = snapshot.idly_workbook_available;
      needsReload = false;
      if (changedDate) resetFilters();
      renderDay();
      scheduleRollover(snapshot.rollover_ms);
      $("inventory-content").hidden = false;
      setStatus("Saved to server");
    } catch (error) {
      if (sequence !== readSequence) return;
      $("load-error").textContent = error.message;
      $("load-error").hidden = false;
      $("retry").hidden = false;
      setStatus("Inventory could not load", true);
    } finally {
      if (sequence === readSequence) {
        $("inventory-content").inert = !$("load-error").hidden;
        $("day-select").disabled = false;
      }
    }
  }

  function saveRequest(path, data) {
    pending++;
    setStatus("Saving…");
    const request = writes.then(() => api(path, data));
    writes = request.catch(() => {});
    return request.then(
      (response) => {
        pending--;
        if (!pending) setStatus("Saved to server");
        if (!needsReload) scheduleRollover(response.rollover_ms);
        liveUpdates?.postMessage("saved");
        return response;
      },
      (error) => {
        pending--;
        setStatus(error.message, true);
        throw error;
      },
    );
  }

  function dayPath(date) {
    return "/api/day/" + encodeURIComponent(date) + "/";
  }

  function stock(item) {
    return { current: Number(item.current), status: item.status, value: Number(item.value) };
  }

  function estimateStock(item) {
    const scale = 1_000_000;
    const units = (value) => Math.round(Number(value) * scale);
    const current = (units(item.open) + units(item.bought) - units(item.used)) / scale;
    const status = current <= 0 ? "out" : current <= Number(item.reorder) ? "low" : "in";
    return { current, status, value: Math.max(0, current) * Number(item.cost) };
  }

  function totals(items) {
    const result = { in: 0, low: 0, out: 0, value: 0, units: new Map() };
    for (const item of items) {
      const { status, value, current } = stock(item);
      result[status]++;
      if (manager) result.value += value;
      result.units.set(item.unit, (result.units.get(item.unit) ?? 0) + current);
    }
    return result;
  }

  function node(tag, content, className) {
    const element = document.createElement(tag);
    if (content !== undefined) element.textContent = content;
    if (className) element.className = className;
    return element;
  }

  function option(value, name) {
    return new Option(name, value);
  }

  function categories() {
    return [...new Set(currentDay.items.map((item) => item.category))].sort((a, b) => a.localeCompare(b));
  }

  function renderMetrics() {
    const total = totals(currentDay.items);
    for (const state of Object.keys(states)) $("count-" + state).textContent = total[state];
    if (manager) {
      $("total-value").textContent = valueFormat.format(total.value);
      $("status-filter").value = statusFilter;
    }
    for (const button of document.querySelectorAll("[data-filter]")) {
      button.setAttribute("aria-pressed", String(button.dataset.filter === statusFilter));
    }
  }

  function updateRow(row, { current, status, value }) {
    row.querySelector(".current").textContent = qtyFormat.format(current);
    const pill = row.querySelector(".pill");
    pill.className = "pill " + status;
    pill.textContent = states[status];
    if (manager) row.lastElementChild.textContent = valueFormat.format(value);
  }

  function inventoryRow(item) {
    const row = node("tr");
    const itemCell = node("td");
    const details = manager ? node("button", item.name, "item-button") : node("strong", item.name);
    if (manager) details.addEventListener("click", () => openItem(item));
    itemCell.append(details, node("span", item.category + " · " + item.unit, "item-meta"));
    row.append(itemCell);
    for (const [key, label] of Object.entries(qtyFields)) {
      const cell = node("td", undefined, "num");
      cell.dataset.label = key === "open" ? "Opening" : label;
      if (isCurrent()) {
        const input = node("input", undefined, "qty");
        input.type = "number";
        if (key !== "open") input.min = "0";
        input.step = "0.000001";
        input.inputMode = "decimal";
        input.value = String(Number(item[key]));
        input.setAttribute("aria-label", item.name + " — " + label);
        input.addEventListener("input", () => {
          if (!input.validity.valid) return;
          updateRow(row, estimateStock({ ...item, [key]: input.value || "0" }));
        });
        input.addEventListener("change", async () => {
          if (!input.validity.valid || !isCurrent()) {
            input.value = String(Number(item[key]));
            updateRow(row, stock(item));
            setStatus("Enter a valid quantity for the current day.", true);
            return;
          }
          const value = input.value || "0";
          if (Number(value) === Number(item[key])) {
            input.value = String(Number(item[key]));
            return;
          }
          input.readOnly = true;
          try {
            const response = await saveRequest(dayPath(currentDay.date) + "items/" + encodeURIComponent(item.id) + "/", { [key]: value });
            Object.assign(item, response.item);
            renderMetrics();
            if (statusFilter && item.status !== statusFilter && view === "stock") renderStock();
            if (view === "summary") renderSummary();
          } catch {
            // The server error is displayed by saveRequest. Restore the recorded quantity.
          } finally {
            input.readOnly = false;
            input.value = String(Number(item[key]));
            updateRow(row, stock(item));
          }
        });
        input.addEventListener("keydown", (event) => {
          if (event.key === "Enter") input.blur();
        });
        cell.append(input);
      } else {
        cell.textContent = qtyFormat.format(item[key]);
      }
      row.append(cell);
    }
    const statusCell = node("td");
    statusCell.append(node("span", undefined, "pill"));
    const currentCell = node("td", undefined, "num current");
    currentCell.dataset.label = "Current";
    row.append(currentCell, statusCell);
    if (manager) {
      const valueCell = node("td", undefined, "num");
      valueCell.dataset.label = "Value";
      row.append(valueCell);
    }
    updateRow(row, stock(item));
    return row;
  }

  function filteredItems() {
    const query = $("search").value.trim().toLowerCase();
    const category = $("category").value;
    return currentDay.items.filter((item) =>
      (!category || item.category === category) &&
      (!statusFilter || stock(item).status === statusFilter) &&
      [item.name, item.id, item.category, item.zone ?? ""].some((value) => value.toLowerCase().includes(query))
    );
  }

  function renderStock() {
    const items = filteredItems();
    $("stock-rows").replaceChildren(...items.map(inventoryRow));
    const label = items.length === currentDay.items.length ? String(items.length) : items.length + " of " + currentDay.items.length;
    const archive = manager && currentDay.date !== today ? " · Archived" : "";
    $("result-count").textContent = label + (items.length === 1 && currentDay.items.length === 1 ? " item" : " items") + archive;
    $("empty-stock").hidden = items.length !== 0;
    if (manager) $("update-stock").disabled = items.length === 0;
    $("clear").hidden = !($("search").value.trim() || $("category").value || statusFilter);
  }

  function renderSummary() {
    const groups = categories().map((category) => {
      const items = currentDay.items.filter((item) => item.category === category);
      return { category, count: items.length, ...totals(items) };
    });
    const max = Math.max(0, ...groups.map((group) => group.value));
    $("summary-rows").replaceChildren(...groups.map((group) => {
      const row = node("tr");
      const label = node("th", group.category);
      label.scope = "row";
      const current = [...group.units].map(([unit, amount]) => qtyFormat.format(amount) + " " + unit).join(" · ");
      row.append(label, ...[group.count, group.in, group.low, group.out, current].map((n) => node("td", n, "num")));
      if (manager) {
        const value = node("td", valueFormat.format(group.value), "num value-cell");
        const bar = node("span", undefined, "bar");
        bar.setAttribute("aria-hidden", "true");
        const fill = node("span");
        fill.style.width = (max ? 100 * group.value / max : 0) + "%";
        bar.append(fill);
        value.append(bar);
        row.append(value);
      }
      return row;
    }));
  }

  function renderView() {
    const showStock = view === "stock";
    $("stock-tab").setAttribute("aria-pressed", String(showStock));
    $("summary-tab").setAttribute("aria-pressed", String(!showStock));
    $("stock-panel").hidden = $("filters").hidden = !showStock;
    $("summary-panel").hidden = showStock;
    if (showStock) renderStock();
    else renderSummary();
  }

  function renderDay() {
    $("date-label").textContent = [dateLabel(currentDay.date), currentDay.shift].filter(Boolean).join(" · ");
    if (manager) {
      $("day-select").replaceChildren(...dates.map((date) => option(date, date === today ? "Today · " + dateLabel(date) : dateLabel(date))));
      $("day-select").value = currentDay.date;
      $("shift-button").hidden = !isCurrent();
      $("update-stock").hidden = !isCurrent();
      $("settings-button").disabled = false;
    }
    const categoryFilter = $("category");
    const previousCategory = categoryFilter.value;
    const allCategories = categories();
    if (!manager && previousCategory && !allCategories.includes(previousCategory)) {
      allCategories.push(previousCategory);
      allCategories.sort((first, second) => first.localeCompare(second));
    }
    const existingCategories = Array.from(categoryFilter.options).slice(1).map((entry) => entry.value);
    if (!categoryFilter.options.length || existingCategories.length !== allCategories.length ||
        existingCategories.some((category, index) => category !== allCategories[index])) {
      categoryFilter.replaceChildren(option("", "All categories"), ...allCategories.map((category) => option(category, category)));
      if (allCategories.includes(previousCategory)) categoryFilter.value = previousCategory;
    }
    renderMetrics();
    renderView();
  }

  const itemForm = $("item-form");
  const textFields = ["name", "category", "unit", "zone"];
  const numberFields = ["reorder", "cost", ...Object.keys(qtyFields)];
  const standardUnits = manager ? [...itemForm.elements.unit.options].map(({ value, text }) => [value, text]) : [];
  function openItem(item) {
    editingId = item?.id ?? "";
    $("item-error").hidden = true;
    $("item-title").textContent = editingId ? editingId + " · Item details" : "Add item";
    const itemCategories = [...new Set([...catalogCategories, ...(item ? [item.category] : [])])];
    itemForm.elements.category.replaceChildren(option("", "Select category"), ...itemCategories.map((category) => option(category, category)));
    const units = standardUnits.map(([value, label]) => option(value, label));
    if (item && !standardUnits.some(([value]) => value === item.unit)) units.push(option(item.unit, item.unit));
    itemForm.elements.unit.replaceChildren(...units);
    for (const key of [...textFields, ...numberFields]) {
      const field = itemForm.elements.namedItem(key);
      field.value = numberFields.includes(key) ? String(Number(item?.[key] ?? 0)) : item?.[key] ?? "";
      field.readOnly = !isCurrent();
    }
    itemForm.elements.category.disabled = itemForm.elements.unit.disabled = !isCurrent();
    itemBaseline = new FormData(itemForm);
    $("save-item").hidden = !isCurrent();
    $("item-dialog").showModal();
  }

  itemForm?.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!isCurrent()) return;
    const data = {};
    for (const key of textFields) data[key] = itemForm.elements.namedItem(key).value.trim();
    for (const key of numberFields) data[key] = itemForm.elements.namedItem(key).value;
    for (const key of ["name", "category", "unit"]) {
      if (!data[key]) {
        const input = itemForm.elements.namedItem(key);
        input.value = "";
        input.reportValidity();
        return;
      }
    }
    const id = editingId;
    const day = currentDay;
    const fields = id
      ? Object.fromEntries(Object.entries(data).filter(([key, value]) => value !== itemBaseline.get(key)))
      : data;
    if (Object.keys(fields).length === 0) {
      $("item-dialog").close();
      return;
    }
    const submit = $("save-item");
    submit.disabled = true;
    $("item-error").hidden = true;
    try {
      const { item } = await saveRequest(dayPath(day.date) + "items/" + (id ? encodeURIComponent(id) + "/" : ""), fields);
      if (id) Object.assign(day.items.find((line) => line.id === id), item);
      else {
        day.items.push(item);
        resetFilters();
      }
      $("item-dialog").close();
      renderDay();
      if (id) [...$("stock-rows").querySelectorAll(".item-button")].find((button) => button.textContent === item.name)?.focus();
      else $("settings-button").focus();
    } catch (error) {
      $("item-error").textContent = error.message;
      $("item-error").hidden = false;
    } finally {
      submit.disabled = false;
    }
  });

  function resetFilters() {
    statusFilter = "";
    $("search").value = "";
    $("category").value = "";
  }

  $("stock-tab").onclick = () => { view = "stock"; renderView(); };
  $("summary-tab").onclick = () => { view = "summary"; renderView(); };
  $("search").oninput = renderStock;
  $("category").onchange = renderStock;
  $("clear").onclick = () => { resetFilters(); renderMetrics(); renderStock(); $("search").focus(); };
  const statusSelect = $("status-filter");
  statusSelect?.addEventListener("change", () => {
    statusFilter = statusSelect.value;
    renderMetrics();
    renderStock();
  });
  for (const button of document.querySelectorAll("[data-filter]")) {
    button.onclick = () => {
      statusFilter = statusFilter === button.dataset.filter ? "" : button.dataset.filter;
      view = "stock";
      renderMetrics();
      renderView();
    };
  }
  for (const button of document.querySelectorAll("[data-close]")) {
    button.onclick = () => button.closest("dialog").close();
  }

  $("day-select")?.addEventListener("change", (event) => loadDay(event.target.value));
  $("retry").onclick = manager ? () => loadDay() : refreshPublic;
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) clearTimeout(publicRefreshTimer);
    else if (manager) checkRollover();
    else refreshPublic();
  });
  window.addEventListener("beforeunload", (event) => {
    if (pending) event.preventDefault();
  });
  $("logout-form")?.addEventListener("submit", async (event) => {
    if (!pending) return;
    event.preventDefault();
    await writes;
    event.target.submit();
  });

  const shiftForm = $("shift-form");
  $("shift-button")?.addEventListener("click", () => {
    shiftForm.elements.shift.value = currentDay.shift;
    $("shift-error").hidden = true;
    $("shift-dialog").showModal();
  });
  shiftForm?.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!isCurrent()) return;
    const submit = event.submitter;
    submit.disabled = true;
    $("shift-error").hidden = true;
    try {
      const response = await saveRequest(dayPath(currentDay.date) + "shift/", { shift: shiftForm.elements.shift.value });
      currentDay.shift = response.shift;
      $("shift-dialog").close();
      $("date-label").textContent = [dateLabel(currentDay.date), currentDay.shift].filter(Boolean).join(" · ");
    } catch (error) {
      $("shift-error").textContent = error.message;
      $("shift-error").hidden = false;
    } finally {
      submit.disabled = false;
    }
  });

  function csvCell(value) {
    if (typeof value === "number") return String(value);
    const safe = /^[\s\uFEFF]*[=+@-]|^[\t\r\n]/.test(value) ? "'" + value : value;
    return '"' + safe.replaceAll('"', '""') + '"';
  }

  $("export")?.addEventListener("click", async () => {
    await writes;
    const rows = [["Date", "Shift / manager", "Item ID", "Item", "Category", "Unit", "Opening", "Purchased", "Used", "Current", "Reorder level", "Status", "Unit cost", "Stock value", "Storage zone"]];
    for (const item of filteredItems()) {
      const { current, status, value } = stock(item);
      rows.push([currentDay.date, currentDay.shift, item.id, item.name, item.category, item.unit, Number(item.open),
        Number(item.bought), Number(item.used), current, Number(item.reorder), states[status], Number(item.cost), Number(value.toFixed(2)), item.zone]);
    }
    const csv = "\uFEFF" + rows.map((row) => row.map(csvCell).join(",")).join("\r\n");
    const url = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
    const link = node("a");
    link.href = url;
    link.download = "Inventory-" + currentDay.date + ".csv";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  });

  const removeForm = $("remove-form");
  const removeSelect = removeForm?.elements.namedItem("item");
  function renderRemoveOptions() {
    const items = currentDay.items.slice().sort((first, second) => first.name.localeCompare(second.name));
    removeSelect.replaceChildren(
      option("", "Select item"),
      ...items.map((item) => option(item.id, item.name + " · " + item.id)),
    );
    $("remove-item").disabled = items.length === 0;
  }

  $("settings-button")?.addEventListener("click", async () => {
    if (!isCurrent()) await loadDay();
    if (!isCurrent()) return;
    $("remove-error").hidden = true;
    $("workbook-error").hidden = true;
    $("workbook-controls").hidden = !idlyWorkbookAvailable;
    renderRemoveOptions();
    $("settings-dialog").showModal();
  });
  $("load-workbook")?.addEventListener("click", async (event) => {
    if (!isCurrent() || !idlyWorkbookAvailable) return;
    if (!window.confirm("Replace today's active inventory with the 74 items in the Idly Shop workbook? Earlier days will stay in the history.")) return;
    const button = event.currentTarget;
    button.disabled = true;
    $("workbook-error").hidden = true;
    try {
      await saveRequest(dayPath(currentDay.date) + "workbook/", {});
      $("settings-dialog").close();
      resetFilters();
      await loadDay();
    } catch (error) {
      $("workbook-error").textContent = error.message;
      $("workbook-error").hidden = false;
    } finally {
      button.disabled = false;
    }
  });
  $("add-item")?.addEventListener("click", () => {
    $("settings-dialog").close();
    openItem();
  });
  removeForm?.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!isCurrent()) return;
    const day = currentDay;
    const item = day.items.find((entry) => entry.id === removeSelect.value);
    if (!item || !window.confirm(`Remove "${item.name}" from today and future days? Previous days will keep the item.`)) return;
    const submit = $("remove-item");
    submit.disabled = true;
    $("remove-error").hidden = true;
    try {
      await saveRequest(dayPath(day.date) + "items/" + encodeURIComponent(item.id) + "/remove/", {});
      day.items = day.items.filter((entry) => entry.id !== item.id);
      renderDay();
      renderRemoveOptions();
      removeSelect.focus();
    } catch (error) {
      $("remove-error").textContent = error.message;
      $("remove-error").hidden = false;
      submit.disabled = false;
    }
  });

  const updateForm = $("update-form");
  const updateSelect = updateForm?.elements.namedItem("stock_item");
  let updateBaseline;
  function showUpdateQuantities() {
    const item = currentDay.items.find((entry) => entry.id === updateSelect.value);
    $("update-error").hidden = true;
    for (const key of Object.keys(qtyFields)) {
      const field = updateForm.elements.namedItem(key);
      field.disabled = !item;
      field.value = item ? String(Number(item[key])) : "";
    }
    $("save-update").disabled = !item;
    updateBaseline = new FormData(updateForm);
  }
  updateSelect?.addEventListener("change", showUpdateQuantities);
  $("update-stock")?.addEventListener("click", () => {
    if (!isCurrent()) return;
    const items = filteredItems();
    updateSelect.replaceChildren(option("", "Select item"), ...items.map((item) => option(item.id, item.name)));
    if (items.length === 1) updateSelect.value = items[0].id;
    showUpdateQuantities();
    $("update-dialog").showModal();
    if (items.length === 1) updateForm.elements.open.focus();
  });
  updateForm?.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!isCurrent()) return;
    const day = currentDay;
    const item = day.items.find((entry) => entry.id === updateSelect.value);
    if (!item) return;
    const changes = {};
    for (const key of Object.keys(qtyFields)) {
      const value = updateForm.elements.namedItem(key).value;
      if (Number(value) !== Number(updateBaseline.get(key))) changes[key] = value;
    }
    if (Object.keys(changes).length === 0) {
      $("update-dialog").close();
      return;
    }
    const submit = $("save-update");
    submit.disabled = true;
    updateSelect.disabled = true;
    $("update-error").hidden = true;
    try {
      const response = await saveRequest(dayPath(day.date) + "items/" + encodeURIComponent(item.id) + "/", changes);
      Object.assign(item, response.item);
      $("update-dialog").close();
      renderMetrics();
      renderView();
      if (!$("update-stock").disabled) $("update-stock").focus();
      else $("search").focus();
    } catch (error) {
      $("update-error").textContent = error.message;
      $("update-error").hidden = false;
    } finally {
      submit.disabled = false;
      updateSelect.disabled = false;
    }
  });

  if (manager) {
    loadDay();
  } else {
    liveUpdates?.addEventListener("message", (event) => {
      if (event.data === "saved") refreshPublic();
    });
    window.addEventListener("online", refreshPublic);
    window.addEventListener("pageshow", (event) => {
      if (event.persisted) refreshPublic();
    });
    refreshPublic();
  }
