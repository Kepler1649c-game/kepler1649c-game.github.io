(() => {
  "use strict";

  const byId = id => document.getElementById(id);
  const day = 86400000;
  const japanDate = new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Tokyo" });
  const grandFeed = "https://script.google.com/macros/s/AKfycbxh4BSM_y5nDE5Z3io9pppbp1B4prswf3GupBO-ZbIYuutyvAUsk8c225npsZ4ZD0YN/exec";
  const numberFormat = new Intl.NumberFormat("ja-JP");
  let pendingData;
  const loadedViews = new Set();
  const loadingViews = new Set();

  function loadData() {
    if (!pendingData) {
      pendingData = fetch("guide-tools-data.json", { cache: "no-cache" })
        .then(response => {
          if (!response.ok) throw new Error("Data unavailable");
          return response.json();
        })
        .catch(error => {
          pendingData = null;
          throw error;
        });
    }
    return pendingData;
  }

  function bindPickups(snapshot) {
    if (snapshot?.origin !== "official" || !snapshot.units.length) throw new Error("Missing pickups");
    const rows = byId("rerun-rows");
    const norm = window.MementoRecommend.norm;
    const portraits = new Map(window.MementoRoster.catalog.map(([element, name, title, url]) => [
      element + norm(title ? `[${title}]${name}` : name), url,
    ]));
    const filters = ["rerun-search", "rerun-element"].map(byId);
    function render() {
      const [search, element] = filters;
      const now = new Date();
      const today = japanDate.format(now);
      const query = search.value.trim().normalize("NFKC").toLowerCase();
      const units = snapshot.units.flatMap(unit => {
        const started = unit.events.filter(([start]) => start.slice(0, 10) <= today
          && (start.length === 10 || Date.parse(start) <= now));
        if (!started.length) return [];
        const active = started.some(([start, end]) => Date.parse(end) > now && start !== today);
        const startsToday = !active && started.some(([start, end]) => start === today && Date.parse(end) > now);
        const lastEnd = started.reduce((last, [, end]) => Date.parse(end) <= now && end > last ? end : last, "");
        const endDate = lastEnd.slice(0, 10);
        const days = endDate ? Math.floor((Date.parse(today) - Date.parse(endDate)) / day) : 0;
        return [{ ...unit, active, startsToday, endDate, days }];
      }).filter(unit => (!element.value || unit.element === element.value)
        && unit.name.normalize("NFKC").toLowerCase().includes(query))
        .sort((a, b) => Number(a.active || a.startsToday) - Number(b.active || b.startsToday) || b.days - a.days || a.name.localeCompare(b.name, "ja"));

      const fragment = document.createDocumentFragment();
      for (const unit of units) {
        const row = document.createElement("tr");
        const name = document.createElement("th");
        name.scope = "row";
        const identity = document.createElement("span");
        identity.className = "rerun-unit";
        const portraitUrl = portraits.get(unit.element + norm(unit.name));
        if (portraitUrl) {
          const image = document.createElement("img");
          image.className = "rerun-portrait";
          image.alt = "";
          image.width = 48;
          image.height = 48;
          image.loading = "lazy";
          image.decoding = "async";
          image.referrerPolicy = "no-referrer";
          image.addEventListener("error", () => image.remove(), { once: true });
          image.src = portraitUrl;
          identity.append(image);
        }
        const label = document.createElement("span");
        label.className = "rerun-unit-text";
        label.textContent = unit.name;
        const details = document.createElement("small");
        details.textContent = unit.element;
        label.append(details);
        identity.append(label);
        name.append(identity);
        const days = document.createElement("td");
        days.textContent = unit.active ? "開催中" : unit.startsToday ? "開始日" : unit.endDate ? `${unit.days}日` : "—";
        days.className = "guide-days";
        if (!unit.active && !unit.startsToday && unit.days >= 180) days.classList.add("guide-accent");
        const last = document.createElement("td");
        last.textContent = unit.endDate || "—";
        row.append(name, days, last);
        fragment.append(row);
      }
      rows.replaceChildren(fragment);
      byId("rerun-status").textContent = units.length
        ? `${units.length}人 · 公式告知で確認済み`
        : "条件に一致するキャラがいません。";
    }
    for (const filter of filters) filter.addEventListener("input", render);
    render();
  }

  async function loadGrand() {
    const response = await fetch(grandFeed, { signal: AbortSignal.timeout(15000) });
    if (!response.ok) throw new Error("Grand Battle data unavailable");
    const snapshot = await response.json();
    if (snapshot.status !== "success" || !Number.isFinite(Date.parse(snapshot.retrievedAt)) ||
        !Array.isArray(snapshot.groups) || !snapshot.groups.length || snapshot.groups.some(group =>
          !Array.isArray(group.worldIds) || !group.worldIds.length ||
          !group.worldIds.every(Number.isSafeInteger) ||
          (group.cutoffBattlePower !== null && !Number.isSafeInteger(group.cutoffBattlePower)))) {
      throw new Error("Invalid Grand Battle data");
    }
    return snapshot;
  }

  function bindGrand(snapshot) {
    const select = byId("grand-group");
    const form = byId("grand-search");
    const input = byId("grand-world");
    const message = byId("grand-message");
    const result = byId("grand-result");
    const region = document.createElement("select");
    const regionLabel = document.createElement("label");
    regionLabel.append("地域", region);
    form.before(regionLabel);
    const regions = [[1000, "日本"], [2000, "韓国"], [3000, "アジア"],
      [4000, "北米"], [5000, "ヨーロッパ"], [6000, "グローバル"]];
    for (const [base, name] of regions) region.add(new Option(name, base));
    const groupName = group => group.worldIds.map(world => "W" + (world % 1000)).join(" / ");
    const groups = new Map(snapshot.groups.map(group => [group.worldIds.join(","), group]));
    const date = new Intl.DateTimeFormat("ja-JP", {
      timeZone: "Asia/Tokyo", dateStyle: "medium", timeStyle: "short"
    });
    byId("grand-date").textContent = "取得日時（日本時間） " + date.format(new Date(snapshot.retrievedAt));
    const note = result.nextElementSibling;
    if (note?.matches("p.help")) {
      note.textContent = "参加可否の目安です。実際のグループ分けはゲーム内で確認してください。";
    }
    byId("grand-source")?.remove();

    function render() {
      const group = groups.get(select.value);
      result.hidden = !group;
      message.textContent = "";
      if (!group) return;
      byId("grand-worlds").textContent = groupName(group);
      byId("grand-power").textContent = group.cutoffBattlePower === null
        ? "48位の記録なし" : numberFormat.format(group.cutoffBattlePower);
    }

    function selectRegion() {
      const base = Number(region.value);
      select.replaceChildren(new Option("選択してください", ""));
      input.placeholder = base === 1000 ? "例 154" : "例 1";
      for (const [id, group] of groups) {
        if (group.worldIds.some(world => world >= base && world < base + 1000)) {
          select.add(new Option(groupName(group), id));
        }
      }
      select.disabled = false;
      render();
    }

    form.addEventListener("submit", event => {
      event.preventDefault();
      const world = Number(input.value);
      const worldId = Number(region.value) + world;
      const match = [...groups].find(([, group]) => group.worldIds.includes(worldId));
      select.value = match?.[0] || "";
      render();
      if (!match) message.textContent = region.selectedOptions[0].text + "の W" + world + " はこの集計に含まれていません。";
    });
    region.addEventListener("change", selectRegion);
    select.addEventListener("change", render);
    selectRegion();
  }

  function loadView() {
    const hash = location.hash;
    if (!["#reruns", "#grand-border"].includes(hash) || loadedViews.has(hash) || loadingViews.has(hash)) return;
    const key = hash === "#reruns" ? "pickup" : "grand";
    const status = byId(key === "pickup" ? "rerun-status" : "grand-date");
    status.textContent = "データを読み込み中…";
    loadingViews.add(hash);
    const snapshot = key === "pickup" ? loadData().then(data => data.pickup) : loadGrand();
    snapshot.then(data => {
      if (location.hash !== hash || loadedViews.has(hash)) return;
      if (key === "pickup") bindPickups(data);
      else bindGrand(data);
      loadedViews.add(hash);
    }).catch(() => {
      status.textContent = "データを読み込めませんでした。ページを再読み込みしてください。";
    }).finally(() => loadingViews.delete(hash));
  }
  window.addEventListener("hashchange", loadView);
  loadView();

})();
