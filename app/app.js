const el = id => document.getElementById(id);
const stages = [...el("flow").children].map(node => node.dataset.step);
const labels = Object.fromEntries([...el("flow").children].map(node => [node.dataset.step, node.textContent.trim()]));
let state = {busy: false, job: null, issues: []};
let revision = -1;
let begin = 0;
let end = 0;
let mode = "";
let viewedStep = "";
let pending = false;
let stopped = false;
let requestVersion = 0;
let requestError = "";
let toastTimer;
let visibleStep = "";

function formatTime(seconds) {
  const ms = Math.round(seconds * 1000);
  const whole = Math.floor(ms / 1000);
  const time = [Math.floor(whole / 3600), Math.floor(whole / 60) % 60, whole % 60]
    .map(value => String(value).padStart(2, "0")).join(":");
  return ms % 1000 ? time + "." + String(ms % 1000).padStart(3, "0").replace(/0+$/, "") : time;
}

function parseTime(input) {
  const value = input.trim();
  if (!/^\d+(?::\d{1,2}){0,2}(?:\.\d{1,3})?$/.test(value)) return NaN;
  return value.split(":").map(Number).reduce((total, part) => total * 60 + part, 0);
}

function setText(id, value) {
  if (el(id).textContent !== value) el(id).textContent = value;
}

function setValue(id, value) {
  if (el(id).value !== value) el(id).value = value;
}

function drawRange() {
  if (!state.info) return;
  const full = state.info.duration;
  for (const key of ["begin", "end"]) el(key + "-range").max = full;
  setValue("begin-range", String(begin));
  setValue("end-range", String(end));
  setValue("begin", formatTime(begin));
  setValue("end", formatTime(end));
  el("range-fill").style.left = (begin / full * 100) + "%";
  el("range-fill").style.right = (100 - end / full * 100) + "%";
  setText("range-length", "片段 " + formatTime(end - begin));
  el("preview").href = "https://www.youtube.com/watch?v=" + state.info.id + "&t=" + Math.floor(begin);
}

function setRange(field, amount) {
  if (!Number.isFinite(amount)) {
    showNotice("請輸入時間，例如 00:06:05 或 365。");
    return drawRange();
  }
  requestError = "";
  showNotice("");
  if (field === "begin") begin = Math.max(0, Math.min(amount, end - 1));
  else end = Math.min(state.info.duration, Math.max(begin + 1, amount));
  drawRange();
}

function showNotice(message) {
  el("notice").hidden = !message;
  setText("notice", message);
}

function toast(message) {
  clearTimeout(toastTimer);
  setText("toast", message);
  el("toast").hidden = false;
  toastTimer = setTimeout(() => { el("toast").hidden = true; }, 2400);
}

function showMode() {
  for (const key of ["local", "web"]) {
    el("tab-" + key).setAttribute("aria-pressed", mode === key);
    el(key + "-steps").hidden = mode !== key;
  }
  el("prompt-details").hidden = !mode;
  if (mode && state.job?.prompts) setValue("prompt", state.job.prompts[mode]);
  el("paste-repair").hidden = mode === "local";
  setText("repair-upload", mode === "local" ? "重新上傳修正後的字幕檔" : "上傳修正方案或字幕檔");
  setText("repair-how", mode === "local"
    ? "貼給 Codex 修好後，等工具偵測字幕檔，再重新嘗試輸出。"
    : "把修正提示詞交給網頁版 AI，讓它一次為每句提供兩個短版。貼上或上傳它回傳的修正方案，工具會試念並選時間放得下的版本。");
}

function drawFlow(step, current, finished) {
  const flow = el("flow");
  const index = stages.indexOf(step);
  const reached = stages.indexOf(current);
  for (const [position, item] of [...flow.children].entries()) {
    const active = !finished && position === index;
    item.classList.toggle("active", active);
    item.classList.toggle("done", !active && (finished || position < reached));
    item.classList.toggle("running", active && state.busy);
    if (active) item.setAttribute("aria-current", "step");
    else item.removeAttribute("aria-current");
  }
  if (visibleStep !== step && flow.scrollWidth > flow.clientWidth) {
    const active = flow.children[index];
    if (active) {
      const offset = active.getBoundingClientRect().left - flow.getBoundingClientRect().left;
      flow.scrollLeft += offset - 12;
    }
  }
  visibleStep = step;
}

function timeEstimate(progress, elapsed) {
  if (progress === null || progress < 0.05 || elapsed < 2) return "處理中";
  if (progress > .975) return "即將完成";
  const remaining = Math.ceil(elapsed * (1 / progress - 1) / 5) * 5;
  if (remaining < 60) return "約剩 " + remaining + " 秒";
  return "約剩 " + Math.ceil(remaining / 60) + " 分鐘";
}

function showProgress() {
  setText("work-title", state.stage === "select" ? "正在讀取影片" : (labels[state.stage] || ""));
  setText("work-description", state.message);
  const meter = el("progress");
  if (state.progress === null) meter.removeAttribute("value");
  else meter.value = state.progress;
  const percent = state.progress === null ? "" : Math.floor(state.progress * 100) + "% · ";
  setText("estimate", percent + timeEstimate(state.progress, state.elapsed));
}

function toggleControls() {
  const locked = pending || state.busy || stopped;
  for (const id of ["new", "history", "exit", "transcribe", "upload", "render", "repair-upload", "repair-file", "repair-apply", "repair-retry", "repair-back", "selection-back", "translation-back", "edit"]) el(id).disabled = locked;
  el("load-form").querySelector("button").disabled = locked;
  el("render").disabled ||= !state.job?.translated;
  el("repair-retry").disabled ||= !state.job?.translated;
  for (const button of el("flow").querySelectorAll("[data-view]")) {
    const allowed = button.dataset.view === "validate" ? repairStep() : state.job?.original;
    button.disabled = locked || !allowed;
  }
  const tracks = state.info?.audioLanguages;
  if (tracks?.length && !state.info.audioFormats?.[""]) el("transcribe").disabled ||= !tracks.includes(el("language").value);
  el("folder").disabled = pending || stopped;
}

function showAudioTrack() {
  const option = el("language").selectedOptions[0];
  const tracks = state.info.audioLanguages;
  if (!tracks) {
    setText("audio-note", "音軌會在下載前重新確認。");
  } else if (tracks.includes(option.value)) {
    setText("audio-note", "將使用 YouTube 的" + option.textContent + "音軌。");
  } else if (!tracks.length || state.info.audioFormats?.[""]) {
    setText("audio-note", "音軌未標註為" + option.textContent + "，轉錄前會先檢查原音。");
  } else {
    setText("audio-note", "找不到" + option.textContent + "音軌，請改選原語。");
  }
}

function drawStatus(next) {
  state = next;
  if (state.revision !== revision) {
    revision = state.revision;
    mode = "";
    viewedStep = "";
    el("local-steps").querySelector("details").open = false;
    el("prompt-details").open = false;
    el("paste-repair").open = false;
    setValue("repair-json", "");
    setValue("youtube", state.info ? "https://www.youtube.com/watch?v=" + state.info.id : "");
    if (state.info) {
      [begin, end] = state.job?.range || [0, state.info.duration];
      setValue("language", state.job?.language || state.info.defaultLanguage || "ja");
      setValue("quality", String(state.job?.quality || state.info.defaultQuality || 720));
      el("thumbnail").src = "https://i.ytimg.com/vi/" + state.info.id + "/mqdefault.jpg";
      setText("video-title", state.info.title);
      setText("video-duration", (state.info.partial ? "目前已儲存範圍至 " : "全片 ") + formatTime(state.info.duration));
      drawRange();
    }
  }
  const job = state.job;
  const isRepair = repairStep();
  const finished = !!job?.result && !state.busy && !state.error && !isRepair;
  const current = state.busy ? state.stage : finished ? "video" : isRepair ? "validate" : job?.original ? "translate" : "select";
  const step = state.busy ? current : viewedStep || current;
  const showResult = finished && !viewedStep;
  drawFlow(step, current, showResult);
  el("selection").hidden = step !== "select" || state.busy;
  el("selection-back").hidden = !viewedStep;
  el("translation-back").hidden = !viewedStep || current === "translate";
  setText("translation-back", isRepair ? "返回時長檢查" : "返回輸出結果");
  el("loaded").hidden = !state.info;
  el("working").hidden = !state.busy;
  if (state.info) showAudioTrack();
  if (state.busy) showProgress();
  el("translation").hidden = step !== "translate" || !job?.original || state.busy;
  el("repair").hidden = step !== "validate" || !isRepair || state.busy;
  el("result").hidden = !showResult;
  el("decision").hidden = !job?.translated && !mode;
  el("render").hidden = !job?.translated;
  if (job?.original) {
    const language = [...el("language").options].find(option => option.value === job.language)?.textContent || job.language;
    setText("project-summary", state.info.title + " · " + job.range.map(formatTime).join(" – ") + " · " + language);
    setText("subtitle-state", job.translated ? "已讀取這個專案的繁中字幕檔" : "等待翻譯完成的繁中字幕檔（.srt）");
    showMode();
  }
  if (isRepair) {
    const hasIssues = state.issues.length > 0;
    setText("repair-title", hasIssues ? "有幾句需要縮短"
      : job.alternativesReady ? "已載入短版修正方案" : "已上傳修正後的字幕檔");
    setText("repair-description", hasIssues
      ? state.issues.length + " 句超過可用時間。只需修這些句子，再重新嘗試輸出。"
      : job.alternativesReady
        ? "重新嘗試輸出時，會逐句試配短版，選用時間放得下的版本。"
        : "重新嘗試輸出時，會再次檢查字幕和配音時長。");
    el("repair-guidance").hidden = !hasIssues;
    setValue("issues", issueText());
  }
  if (showResult) {
    const summary = [];
    if (job.adjusted.length) summary.push("已自動微調 " + job.adjusted.length + " 句的小幅超時。");
    if (job.selectedVariants?.length) summary.push("已採用 " + job.selectedVariants.length + " 句試配通過的短版。");
    if (job.joined?.length) summary.push("已改善 " + job.joined.length + " 處句中銜接。");
    if (job.extension) summary.push("已自動延長畫面 " + job.extension.toFixed(2) + " 秒。");
    el("adjustments").hidden = !summary.length;
    setText("adjustments", summary.join(" "));
  }
  showNotice(requestError || (!isRepair ? state.error : ""));
  toggleControls();
}

function repairStep() {
  return state.issues.length > 0 || (state.stage === "validate" && !state.busy && !state.error);
}

function goTo(step) {
  viewedStep = step;
  requestError = "";
  drawStatus(state);
}

function issueText() {
  return state.issues.map(cue =>
    cue.time + "（可用 " + cue.available.toFixed(2) + " 秒，試配 " + cue.actual.toFixed(2) + " 秒）：" + cue.text
  ).join("\n");
}

function webRepairBudget(cue) {
  const tested = cue.testedText || cue.text;
  const length = [...tested.replace(/[\s\p{P}\p{S}]/gu, "")].length;
  const ratio = cue.actual > 0 ? Math.min(1, cue.available / cue.actual) : 1;
  const estimate = Math.min(length * ratio, cue.available * 4);
  const target = Math.max(1, Math.floor(estimate * 0.85));
  const fallback = Math.max(1, Math.floor(estimate * 0.68));
  const shortest = tested !== cue.text ? "｜已試最短版：" + tested : "";
  return cue.time + "｜可用 " + cue.available.toFixed(2) + " 秒｜已試 " + cue.actual.toFixed(2)
    + " 秒｜標準約 " + target + "、更短約 " + fallback + " 個讀音單位｜原句：" + cue.text + shortest;
}

function repairPrompt() {
  const guidance = "優先移除可省的措辭，保留技能名、判定、方位、數字和分工。"
    + "例如「站在目標圈最前端」可縮成「站圈前緣」。請連同前後句一起讀，避免把「因為」等連接詞留在一句的結尾。";
  if (mode === "local") {
    return state.job.prompts.repair.local + "\n\n"
      + "只縮短下列超時的字幕，其他段落與時間軸保持原樣。"
      + guidance + "請儲存完整繁中 SRT。\n\n" + issueText();
  }
  const sample = JSON.stringify({
    revision: state.job.subtitleRevision,
    repairs: state.issues.map(cue => ({time: cue.time, options: ["改成自然短版", "改成更短的備用句"]}))
  }, null, 2);
  return state.job.prompts.repair.web + "\n\n"
    + "每句請給兩個能直接念的版本，第一個保留自然語序，第二個要明顯更短。"
    + "表中的字數是由實測時長反推、留有餘裕的寫作目標，數字、外語和停頓按實際念法留空間。"
    + guidance + "保留列出的時間碼，只輸出一份修正方案 JSON，可下載或貼文字。"
    + "照下面格式替換每個 options；必要資訊放不下時，寧可超過字數目標，請勿擅改。"
    + "\n\n" + state.issues.map(webRepairBudget).join("\n") + "\n\n" + sample;
}

async function importRepair(content) {
  if (!content.trim()) {
    showNotice("請貼上網頁版 AI 回傳的修正方案。");
    return;
  }
  if (await action("import", {repair: content})) {
    setValue("repair-json", "");
    el("paste-repair").open = false;
    toast("已載入修正方案");
  }
}

async function refresh() {
  if (stopped) return;
  const version = requestVersion;
  try {
    const response = await fetch("api/status");
    const data = await response.json();
    if (response.ok && version === requestVersion) drawStatus(data);
  } catch {
    if (version === requestVersion && !stopped) showNotice("本機程式已關閉或中斷，請重新開啟工具。");
  }
}

async function action(name, data = {}) {
  if (pending || stopped) return;
  pending = true;
  requestVersion++;
  requestError = "";
  toggleControls();
  try {
    const response = await fetch("api/" + name, {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(data)
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "操作失敗。");
    if (name === "exit") {
      stopped = true;
      showNotice("程式已結束，可以關閉分頁。");
      return;
    }
    if (name === "reopen") el("projects").close();
    if (name === "render" || name === "transcribe") viewedStep = "";
    await refresh();
    return true;
  } catch (error) {
    requestError = error.message;
    showNotice(requestError);
  } finally {
    pending = false;
    toggleControls();
  }
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    toast("已複製到剪貼簿");
  } catch {
    const temporary = document.createElement("textarea");
    temporary.className = "sr-only";
    temporary.value = text;
    document.body.append(temporary);
    temporary.select();
    const copied = document.execCommand("copy");
    temporary.remove();
    toast(copied ? "已複製到剪貼簿" : "請展開文字後手動複製");
  }
}

el("load-form").addEventListener("submit", event => { event.preventDefault(); action("load", {url: el("youtube").value}); });
for (const key of ["begin", "end"]) {
  el(key + "-range").addEventListener("input", event => setRange(key, Number(event.target.value)));
  el(key).addEventListener("change", event => setRange(key, parseTime(event.target.value)));
  el(key).addEventListener("keydown", event => { if (event.key === "Enter") event.currentTarget.blur(); });
}
el("language").addEventListener("change", () => { showAudioTrack(); toggleControls(); });
el("transcribe").addEventListener("click", () => action("transcribe", {start: begin, end, language: el("language").value, quality: Number(el("quality").value)}));
for (const name of ["render", "folder", "exit", "new"]) el(name).addEventListener("click", () => action(name));
for (const key of ["local", "web"]) {
  el("tab-" + key).addEventListener("click", () => { mode = key; drawStatus(state); });
  el("copy-" + key).addEventListener("click", () => {
    if (state.job?.prompts) copyText(state.job.prompts[key]);
  });
}
el("edit").addEventListener("click", () => goTo("translate"));
el("repair-back").addEventListener("click", () => goTo("translate"));
for (const id of ["selection-back", "translation-back"]) el(id).addEventListener("click", () => goTo(""));
for (const button of el("flow").querySelectorAll("[data-view]")) {
  button.addEventListener("click", () => goTo(button.dataset.view === "validate" ? "" : button.dataset.view));
}
el("repair-retry").addEventListener("click", () => action("render"));
el("repair-upload").addEventListener("click", () => el("repair-file").click());
el("repair-apply").addEventListener("click", () => importRepair(el("repair-json").value));
el("repair-file").addEventListener("change", async event => {
  const [file] = event.target.files;
  if (file) {
    const content = await file.text();
    if (file.name.toLowerCase().endsWith(".json")) await importRepair(content);
    else if (await action("import", {subtitle: content})) toast("已匯入繁中字幕");
  }
  event.target.value = "";
});
el("copy-repair").addEventListener("click", () => copyText(repairPrompt()));
el("upload").addEventListener("change", async event => {
  const [file] = event.target.files;
  if (file && await action("import", {subtitle: await file.text()})) toast("已匯入繁中字幕");
  event.target.value = "";
});
el("history").addEventListener("click", async () => {
  try {
    const response = await fetch("api/history");
    const projects = await response.json();
    if (!response.ok) throw new Error("讀取專案紀錄失敗。");
    const list = el("project-list");
    list.replaceChildren();
    if (!projects.length) list.textContent = "還沒有完成轉錄的專案。";
    for (const project of projects) {
      const button = document.createElement("button");
      const title = document.createElement("strong");
      title.textContent = project.title;
      const range = document.createElement("span");
      range.textContent = project.id.slice(0, 8).replace(/(\d{4})(\d\d)(\d\d)/, "$1/$2/$3") + " · " + project.range.map(formatTime).join(" – ");
      button.append(title, range);
      button.addEventListener("click", () => action("reopen", {id: project.id}));
      list.append(button);
    }
    el("projects").showModal();
  } catch (error) {
    showNotice(error.message);
  }
});
refresh();
setInterval(() => { if (!pending) refresh(); }, 900);
