(() => {
  "use strict";

  const byId = id => document.getElementById(id);
  const day = 86400000;
  const japanDate = new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Tokyo" });
  const grandSource = new URL("https://ichigogames.net/mementomori/grand_battle_line/");
  const numberFormat = new Intl.NumberFormat("ja-JP");
  let pendingData;
  const loadedViews = new Set();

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

  function bindGrand(snapshot) {
    if (!snapshot?.groups?.length) throw new Error("Missing groups");
    const select = byId("grand-group");
    const form = byId("grand-search");
    const message = byId("grand-message");
    const result = byId("grand-result");
    const source = byId("grand-source");
    byId("grand-date").textContent = [snapshot.schedule && `開催期間 ${snapshot.schedule}`, `集計日 ${snapshot.date}`].filter(Boolean).join(" · ");
    for (const group of snapshot.groups) {
      select.add(new Option(group.worlds.map(world => `W${world}`).join(" / "), group.id));
    }
    select.disabled = false;
    function render() {
      const group = snapshot.groups.find(entry => entry.id === select.value);
      const url = new URL(grandSource);
      if (group) url.searchParams.set("group_id", group.id);
      source.href = url.href;
      result.hidden = !group;
      if (!group) return;
      message.textContent = group.power === undefined ? "このグループの最新データはまだ取得できていません。" : "";
      byId("grand-worlds").textContent = group.worlds.map(world => `W${world}`).join(" / ");
      byId("grand-power").textContent = group.power === undefined ? "集計データ未取得" : group.power === null
        ? "48位の記録なし" : numberFormat.format(group.power);
    }
    form.addEventListener("submit", event => {
      event.preventDefault();
      const world = Number(byId("grand-world").value);
      const group = snapshot.groups.find(entry => entry.worlds.includes(world));
      select.value = group?.id || "";
      render();
      if (!group) message.textContent = `W${world} はこの集計に含まれていません。`;
    });
    select.addEventListener("change", () => {
      message.textContent = "";
      render();
    });
  }

  function loadView() {
    const hash = location.hash;
    if (!["#reruns", "#grand-border"].includes(hash) || loadedViews.has(hash)) return;
    const key = hash === "#reruns" ? "pickup" : "grand";
    const status = byId(key === "pickup" ? "rerun-status" : "grand-date");
    status.textContent = "データを読み込み中…";
    loadData().then(data => {
      if (location.hash !== hash || loadedViews.has(hash)) return;
      if (key === "pickup") bindPickups(data.pickup);
      else bindGrand(data.grand);
      loadedViews.add(hash);
    }).catch(() => {
      status.textContent = "データを読み込めませんでした。ページを再読み込みしてください。";
    });
  }
  window.addEventListener("hashchange", loadView);
  loadView();

})();
