/*
 * Admin Mini App (spec sections 25-34). Mobile-first, tabbed, large buttons.
 * Each page calls the /api/admin/* endpoints. Auth via Telegram initData header.
 */
const PAGES = [
  ["timeline", "Feed"],
  ["today", "Today"], ["schedule", "Schedule"], ["assignments", "Tasks"],
  ["weekly", "Weekly"], ["cleaning", "Cleaning"], ["reminders", "Reminders"], ["staff", "Staff"],
  ["checklists", "Checklists"], ["timing", "Timing"], ["evidence", "Evidence"],
  ["recoveries", "Recoveries"], ["reviews", "OIC Reviews"], ["announcements", "Announce"],
  ["reports", "Reports"], ["settings", "Settings"], ["test", "Test"],
];

// The Store OIC gets a restricted view: Schedule only (to reassign staff when
// the admin is unavailable). The admin sees everything.
let ME = { is_admin: true, is_oic: false, role: "Admin" };
let REM_ROLES = ["opener", "closer", "both", "peak", "group"];
let REM_WEEKDAYS = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"];
const ROLE_LABEL = { opener: "Opener", closer: "Closer", both: "Both opener & closer",
                     peak: "Peak support", group: "Whole group (no tag)" };

document.addEventListener("DOMContentLoaded", init);

async function init() {
  tgInit();
  try { ME = await api("/api/me"); } catch (e) { /* fall back to full view */ }
  renderTabs();
  const def = ME.is_admin ? (qs("page") || "timeline") : "schedule";
  go(def);
}

function visiblePages() {
  if (ME.is_admin) return PAGES;
  return PAGES.filter(([id]) => id === "schedule");  // OIC: schedule only
}

function renderTabs() {
  document.getElementById("tabbar").innerHTML = visiblePages().map(
    ([id, label]) => `<button data-tab="${id}">${label}</button>`).join("");
  document.querySelectorAll("[data-tab]").forEach(b =>
    b.onclick = () => go(b.getAttribute("data-tab")));
}

function setActive(page) {
  document.querySelectorAll("[data-tab]").forEach(b =>
    b.classList.toggle("active", b.getAttribute("data-tab") === page));
}

async function go(page) {
  // Non-admins are limited to the pages their role can see.
  if (!visiblePages().some(([id]) => id === page)) page = "schedule";
  setActive(page);
  const app = document.getElementById("app");
  app.innerHTML = `<div class="spinner">Loading…</div>`;
  try { await PAGE_FN[page](app); }
  catch (e) { showError(e.message); app.innerHTML = ""; }
}

let ADMIN_DATE = null;  // which operating date the Today tab is viewing
let TL_DATE = null;     // which date the Feed (timeline) tab is viewing
const today = () => ADMIN_DATE || qs("date") || new Date().toISOString().slice(0, 10);

const PAGE_FN = {
  /* --------------------------------------------------------------- FEED */
  // One simple, ordered list of everything the bot will post to the group
  // today — checklists, weekly tasks, shift reminders, recaps — with the time,
  // who gets tagged, whether it's already been sent, and a Re-announce button.
  async timeline(app) {
    const d = TL_DATE || new Date().toISOString().slice(0, 10);
    const [data, staffResp] = await Promise.all([
      api(`/api/admin/timeline?date=${d}`),
      api(`/api/admin/staff`),
    ]);
    const staff = (staffResp.staff || []).filter(s => isTrue(s.Active));
    const staffOpts = (sel) => `<option value="">— unassigned —</option>` + staff.map(s =>
      `<option value="${esc(s["Staff ID"])}" ${sel === s["Staff ID"] ? "selected" : ""}>${esc(s["Staff Name"])}</option>`).join("");
    const todayStr = new Date().toISOString().slice(0, 10);
    if (data.error) {
      app.innerHTML = `<h1>Feed</h1><div class="card"><p class="sub">Couldn't load the feed: ${esc(data.error)}</p></div>`;
      return;
    }
    const shiftBadge = data.day_closed
      ? `<p class="sub" style="color:#b00;font-weight:700">🚫 Store CLOSED this day</p>`
      : (data.shift_mode === "B"
        ? `<p class="sub" style="color:#c2185b;font-weight:700">🌓 Shift B (half day) — opens ${esc(data.duty_start||"16:00")}. No handover; general-cleaning &amp; weekly checklists skipped.</p>`
        : "");
    let h = `<h1>Feed</h1>
      <p class="sub">Everything the bot will post to the group — in order. Tap
        <b>Re-announce</b> to send one again, or reassign who gets tagged
        (today only — other days are untouched).</p>
      ${shiftBadge}
      <div class="card"><label>Date</label>
        <input type="date" value="${esc(data.date)}" onchange="setTimelineDate(this.value)"/>
        ${data.date !== todayStr ? `<button class="ghost" onclick="setTimelineDate('${todayStr}')">↩︎ Today</button>` : ""}</div>`;
    if (!data.events.length) {
      h += `<div class="card"><p class="sub">Nothing is scheduled to post to the group on this date.</p></div>`;
    }
    data.events.forEach((ev, i) => {
      const pill = ev.skipped
        ? `<span class="pill bad">Off</span>`
        : (ev.sent ? `<span class="pill ok">Sent</span>`
                   : `<span class="pill warn">Upcoming</span>`);
      // On/off toggle for the day (first control on every row).
      let controls = ev.can_toggle
        ? `<button class="${ev.skipped ? "secondary" : "ghost"}" onclick="toggleEvent('${esc(ev.kind)}','${esc(ev.ref)}','${esc(data.date)}',${ev.skipped ? "false" : "true"})">${ev.skipped ? "🔔 Turn ON for today" : "🔕 Turn OFF for today"}</button>`
        : "";
      if (!ev.skipped && ev.can_announce) {
        controls += `<button class="ghost" onclick="announceEvent('${esc(ev.kind)}','${esc(ev.ref)}','${esc(data.date)}')">📣 Re-announce to group</button>`;
      }
      if (!ev.skipped && ev.reassignable) {
        // Already fired → changing the person also re-posts to the group tagging
        // them. Not fired yet → just set who'll be tagged when it posts.
        const btn = ev.sent ? "💾 Reassign & re-announce" : "💾 Save for today";
        controls += `
          <label class="muted" style="display:block;margin-top:8px">Reassign (today only)</label>
          <select id="tlsel_${i}">${staffOpts(ev.staff_id)}</select>
          <button class="secondary" onclick="reassignEvent('${esc(ev.kind)}','${esc(ev.ref)}','${esc(data.date)}',${ev.sent ? "true" : "false"},'tlsel_${i}')">${btn}</button>`;
      }
      h += `<div class="card"${ev.skipped ? ` style="opacity:.6"` : ""}>
        <div class="row">
          <strong>${esc(ev.at)} · ${ev.icon} ${esc(ev.label)}</strong>
          ${pill}
        </div>
        <div class="muted">👤 ${esc(ev.who || "—")}</div>
        ${controls}
      </div>`;
    });
    app.innerHTML = h;
  },

  /* -------------------------------------------------------------- TODAY */
  async today(app) {
    const dateStr = today();
    const todayStr = new Date().toISOString().slice(0, 10);
    const picker = `<div class="card"><label>View / complete checklists for date</label>
        <input type="date" value="${esc(dateStr)}" onchange="setAdminDate(this.value)"/>
        ${dateStr !== todayStr ? `<button class="ghost" onclick="setAdminDate('${todayStr}')">↩︎ Back to today</button>` : ""}</div>`;
    let d;
    try {
      d = await api(`/api/admin/today?date=${dateStr}`);
    } catch (e) {
      // Keep the date picker on screen so a bad date doesn't trap the user.
      app.innerHTML = `<h1>Today — ${esc(dateStr)}</h1>${picker}
        <div class="card"><p class="sub">Couldn't load this date: ${esc(e.message || "error")}.
        Pick another date above.</p></div>`;
      return;
    }
    if (d.error) {
      app.innerHTML = `<h1>Today — ${esc(d.date)}</h1>${picker}
        <div class="card"><p class="sub">Couldn't load this date: ${esc(d.error)}</p></div>`;
      return;
    }
    let h = `<h1>Today — ${esc(d.date)}</h1>${picker}
      <p class="sub">Status: ${esc(d.day_status || "—")} • Opener: ${esc(d.opener||"—")} • Closer: ${esc(d.closer||"—")}</p>`;
    if (!d.tasks.length) {
      h += `<div class="card"><p class="sub">No checklists have been released for this date yet.</p></div>`;
    }
    d.tasks.forEach(t => {
      // Admin can open & complete ANY task (missed or not) on the staff's behalf —
      // works before OR after cutoff. Shown for every real task except a
      // closed-day placeholder. The button label reflects whether it's done yet.
      const canComplete = t.task_id && !t.closed;
      const label = t.submitted ? "✍️ Re-open / edit as admin" : "✍️ Complete as admin";
      h += `<div class="card"><div class="row"><strong>${esc(t.checklist_type)}</strong>
        ${statusPill(t.status)}</div>
        <div class="muted">${esc(t.assigned||"—")} • ${esc(t.result||"")} ${esc(t.evidence||"")}</div>
        ${verifyLine(t)}
        ${t.missing && t.missing.length ? `<div class="muted">Missing: ${t.missing.map(esc).join(", ")}</div>` : ""}
        <div class="muted">Resolution: ${esc(t.resolution||"")}</div>
        ${canComplete ? `<button onclick="completeAsAdmin('${esc(t.task_id)}')">${label}</button>` : ""}
        ${t.submitted ? `<button class="ghost" onclick="taskReview('${esc(t.task_id)}')">🔍 Send me evidence &amp; decisions</button>` : ""}
        ${t.submitted ? `<button class="ghost" onclick="requestReupload('${esc(t.task_id)}')">📸 Ask for re-upload in group</button>` : ""}
        ${(!t.closed && t.task_id) ? `<button class="ghost" onclick="nudgeTask('${esc(t.task_id)}')">📣 Nudge group now</button>` : ""}
        ${t.submitted ? `<button class="ghost" onclick="reannounce('${esc(t.task_id)}')">📣 Re-announce to group</button>` : ""}
        ${(!t.closed && t.task_id) ? `<button class="ghost" onclick="clearTask('${esc(t.task_id)}')">🧹 Mark Not Submitted &amp; clear</button>` : ""}</div>`;
    });
    h += `<button class="secondary" onclick="sendEvidence('${esc(d.date)}')">📤 Send All Evidence Here</button>
      <button class="ghost" onclick="markClosed('${esc(d.date)}')">Mark This Day Closed</button>`;
    app.innerHTML = h;
  },

  /* ----------------------------------------------------------- SCHEDULE */
  async schedule(app) {
    // The official weekly template is ADMIN-ONLY — the OIC must only change
    // specific dates, never the standing template (so her edits actually move the
    // day, not every future week). Skip fetching it for a non-admin.
    const data = await api(`/api/admin/schedule`);
    const official = ME.is_admin ? await api(`/api/admin/official-schedule`) : { rows: [] };
    const staff = (await api(`/api/admin/staff`)).staff.filter(s => isTrue(s.Active));
    const opts = (sel) => staff.map(s =>
      `<option value="${esc(s["Staff ID"])}" ${sel===s["Staff ID"]?"selected":""}>${esc(s["Staff Name"])}</option>`).join("");
    const WD = { MON:"Monday", TUE:"Tuesday", WED:"Wednesday", THU:"Thursday",
                 FRI:"Friday", SAT:"Saturday", SUN:"Sunday" };

    let h = `<h1>Schedule</h1>`;
    // ---- Official weekly template (followed automatically every week) — ADMIN ONLY ----
    if (ME.is_admin) {
      h += `<div class="card" style="background:#f4f8ff">
        <h2>⭐ Official weekly schedule</h2>
        <p class="sub">Set this once. Every week follows it automatically — no need to
          re-apply. Editing a specific date below never changes this template.</p>
      </div>`;
      official.rows.forEach(r => {
        h += `<div class="card"><strong>${esc(WD[r.weekday]||r.weekday)}</strong>
          <label>Opener</label><select id="oop_${r.weekday}"><option value="">—</option>${opts(r.opener_staff_id)}</select>
          <label>Closer</label><select id="ocl_${r.weekday}"><option value="">—</option>${opts(r.closer_staff_id)}</select>
          <label>Closing peak support (optional)</label><select id="opk_${r.weekday}"><option value="">— none —</option>${opts(r.closing_peak_staff_id)}</select>
          <button class="ghost" onclick="saveOfficial('${r.weekday}')">💾 Save ${esc(WD[r.weekday]||r.weekday)}</button></div>`;
      });
    }

    // ---- Per-date overrides (shows the effective person for each day) ----
    h += `<div class="card" style="background:#fff7f0">
        <h2>📅 ${ME.is_admin ? "This week" : "Edit a specific day"}</h2>
        <p class="sub">${ME.is_admin
          ? "Each day follows the official schedule unless you override it here (e.g. a no-show or swap). “(official)” means it's coming from the template."
          : "Change the staff for a specific date only. This never changes the standing weekly schedule."}</p>
      </div>`;
    const tag = (src) => src === "official"
      ? ` <span class="sub" style="color:#c97a00">(official)</span>`
      : (src === "none" ? ` <span class="sub" style="color:#b00">(unassigned)</span>` : "");
    data.rows.forEach(r => {
      const isB = r.shift_mode === "B";
      h += `<div class="card"${isB ? ` style="background:#fff0f6"` : ""}><strong>${esc(r.date)} (${esc(WD[r.day]||r.day||"")})</strong>
        ${isB ? `<p class="sub" style="color:#c2185b;font-weight:700">🌓 Shift B (half day)</p>` : ""}
        <label>Status</label>
        <select id="st_${r.date}"><option ${r.status==="OPEN"?"selected":""}>OPEN</option>
          <option ${r.status==="CLOSED"?"selected":""}>CLOSED</option></select>
        <label>Shift</label>
        <select id="sh_${r.date}">
          <option value="A" ${!isB?"selected":""}>A — normal full day</option>
          <option value="B" ${isB?"selected":""}>B — half day / holiday</option></select>
        <label>Duty start <span class="sub">(Shift B only — opening posts at this time)</span></label>
        <input type="time" id="ds_${r.date}" value="${esc(r.duty_start||'16:00')}"/>
        <p class="sub">On Shift B the opener also closes (no handover); general-cleaning &amp; weekly checklists are skipped, and reminders before duty-start are muted. Leave Closer blank to let the opener close.</p>
        <label>Opener${tag(r.opener_src)}</label><select id="op_${r.date}"><option value="">—</option>${opts(r.opener_id)}</select>
        <label>Closer${isB?"":tag(r.closer_src)}</label><select id="cl_${r.date}"><option value="">${isB?"— opener closes —":"—"}</option>${opts(isB ? r.explicit_closer_id : r.closer_id)}</select>
        <label>Closing peak support${isB?"":tag(r.peak_src)}</label><select id="pk_${r.date}"><option value="">— none —</option>${opts(isB ? r.explicit_peak_id : r.peak_id)}</select>
        <button class="ghost" onclick="saveSched('${r.date}')">💾 Save ${esc(r.date)}</button>
        <button class="secondary" onclick="notifyAssignment('${r.date}')">📢 Notify Group</button></div>`;
    });
    h += `<button class="secondary" onclick="copyWeek()">Copy This Week → Next Week</button>`;
    app.innerHTML = h;
  },

  /* ------------------------------------------------ WEEKLY ACCOUNTABILITY */
  async weekly(app) {
    const data = await api(`/api/admin/weekly`);
    const staff = (await api(`/api/admin/staff`)).staff.filter(s => isTrue(s.Active));
    const WD = ["MON","TUE","WED","THU","FRI","SAT","SUN"];
    const WDFULL = { MON:"Monday", TUE:"Tuesday", WED:"Wednesday", THU:"Thursday",
                     FRI:"Friday", SAT:"Saturday", SUN:"Sunday" };
    const sopts = (sel) => staff.map(s =>
      `<option value="${esc(s["Staff ID"])}" ${sel===s["Staff ID"]?"selected":""}>${esc(s["Staff Name"])}</option>`).join("");
    const wopts = (sel) => WD.map(w =>
      `<option value="${w}" ${sel===w?"selected":""}>${WDFULL[w]}</option>`).join("");
    const badge = { "Verified":"✅ Verified", "Doer Done":"🟠 Needs verifying",
                    "Pending":"🟡 Pending", "Missing":"🔴 Missing" };

    let h = `<h1>Weekly Checklists</h1>
      <div class="card" style="background:#f4f8ff">
        <p class="sub">Recurring accountability checklists (e.g. General Cleaning).
          Each is one photo-proof item: the <b>doer</b> photographs the finished paper,
          then a <b>different</b> staffer (next shift or the OIC) photographs it again
          with their verification checks. Both happen in the staff group by photo.</p>
        <p class="sub" style="margin-top:6px">🧹 General Cleaning now has its own
          <b>Cleaning</b> tab (recurring schedule + reminders + verification).</p>
      </div>`;

    // ---- This week's occurrences (with per-week doer override) ----
    h += `<div class="card" style="background:#fff7f0"><h2>📅 This week</h2>
      <p class="sub">Override a single week's doer here (doesn't change the default).</p></div>`;
    if (!data.instances.length) {
      h += `<div class="card"><p class="sub">No occurrences generated for this week yet.</p></div>`;
    }
    data.instances.forEach(i => {
      h += `<div class="card"><strong>${esc(i.title)}</strong>
        <div class="muted">${esc(WDFULL[i.weekday]||i.weekday)} ${esc(i.date)} • ${esc(badge[i.status]||i.status)}${i.checker_name?` • by ${esc(i.checker_name)}`:""}</div>
        <label>Doer (this week)</label>
        <select id="wi_${i.instance_id}"><option value="">— unassigned —</option>${sopts(i.doer_staff_id)}</select>
        <button class="ghost" onclick="saveWeeklyOverride('${i.instance_id}')">💾 Save doer</button></div>`;
    });

    // ---- The permanent library ----
    h += `<div class="card" style="background:#f4f8ff"><h2>📚 Weekly task library</h2></div>`;
    data.defs.filter(d => d.active).forEach(d => {
      h += `<div class="card"><strong>${esc(d.title)}</strong>
        <label>Title</label><input id="wt_title_${d.weekly_id}" value="${esc(d.title||"")}"/>
        <label>Instructions (optional)</label><input id="wt_instr_${d.weekly_id}" value="${esc(d.instructions||"")}"/>
        <label>Day</label><select id="wt_day_${d.weekly_id}">${wopts(d.weekday)}</select>
        <label>Time (24h, e.g. 11:00)</label><input id="wt_time_${d.weekly_id}" value="${esc(d.time||"")}"/>
        <label>Reminder times (comma, e.g. 11:30,12:30)</label><input id="wt_rem_${d.weekly_id}" value="${esc(d.reminder_times||"")}"/>
        <label>Cutoff time (e.g. 13:00)</label><input id="wt_cut_${d.weekly_id}" value="${esc(d.cutoff_time||"")}"/>
        <label>Default doer</label><select id="wt_doer_${d.weekly_id}"><option value="">— none —</option>${sopts(d.default_doer_staff_id)}</select>
        <label style="display:flex;align-items:center;gap:8px;font-weight:500;margin-top:10px">
          <input type="checkbox" id="wt_verify_${d.weekly_id}" style="width:auto" ${d.requires_verification?"checked":""}/>
          Require a 2nd person to verify (two-step)</label>
        <p class="muted" style="margin-top:4px">Off = one photo completes it. On = the doer submits, then a different staffer/OIC replies with a photo to verify.</p>
        <button class="ghost" onclick="saveWeekly('${d.weekly_id}')">💾 Save</button>
        <button class="ghost" onclick="deleteWeekly('${d.weekly_id}')">🗑 Remove</button></div>`;
    });

    // ---- Add new ----
    h += `<div class="card"><h2>➕ Add a weekly task</h2>
      <label>Title</label><input id="nw_title" placeholder="e.g. General Cleaning"/>
      <label>Instructions (optional)</label><input id="nw_instr" placeholder="What to check / photograph"/>
      <label>Day</label><select id="nw_day">${wopts("MON")}</select>
      <label>Time (24h)</label><input id="nw_time" placeholder="11:00"/>
      <label>Reminder times (comma)</label><input id="nw_rem" placeholder="11:30,12:30"/>
      <label>Cutoff time</label><input id="nw_cut" placeholder="13:00"/>
      <label>Default doer</label><select id="nw_doer"><option value="">— none —</option>${sopts("")}</select>
      <label style="display:flex;align-items:center;gap:8px;font-weight:500;margin-top:10px">
        <input type="checkbox" id="nw_verify" style="width:auto"/>
        Require a 2nd person to verify (two-step)</label>
      <p class="muted" style="margin-top:4px">Leave OFF for a simple one-photo task. Turn ON only if you want a different person to verify the same sheet.</p>
      <button onclick="addWeekly()">➕ Add weekly task</button></div>`;
    app.innerHTML = h;
  },

  /* --------------------------------------------------------- CLEANING */
  async cleaning(app) {
    const data = await api(`/api/admin/cleaning`);
    const staff = (data.staff || []).filter(s => isTrue(s.Active));
    const WD = ["MON","TUE","WED","THU","FRI","SAT","SUN"];
    const WDFULL = { MON:"Monday", TUE:"Tuesday", WED:"Wednesday", THU:"Thursday",
                     FRI:"Friday", SAT:"Saturday", SUN:"Sunday" };
    const sopt1 = (sel) => `<option value="">— none —</option>` + staff.map(s =>
      `<option value="${esc(s["Staff ID"])}" ${sel===s["Staff ID"]?"selected":""}>${esc(s["Staff Name"])}</option>`).join("");
    const wopt = (sel) => WD.map(w => `<option value="${w}" ${sel===w?"selected":""}>${WDFULL[w]}</option>`).join("");

    let h = `<h1>🧹 Cleaning</h1>
      <div class="card" style="background:#eafaf0"><p class="sub">Set the recurring
        general-cleaning schedule once. Each event has a <b>clean step</b> (cleaners send the
        completed sheet) and a <b>verify step</b> the next day (a verifier checks the work and
        sends the verified sheet). Reminders + photo verification follow whoever's assigned,
        automatically every week.</p></div>`;

    // ---- Scheduled occurrences (this week + upcoming) ----
    const occCard = (o, i) => {
      const multi = o.role === "completed";
      const roleLabel = multi ? "🧹 Completed sheet" : "🔎 Verify sheet";
      const evName = o.event_label ? esc(o.event_label) + " — " : "";
      const aids = o.assignee_staff_ids || [];
      let staffControls, saveArgs;
      if (multi) {
        staffControls = `<label>Cleaner 1</label><select id="co_c1_${i}">${sopt1(aids[0]||"")}</select>
        <label>Cleaner 2</label><select id="co_c2_${i}">${sopt1(aids[1]||"")}</select>`;
        saveArgs = `'co_c1_${i}','co_c2_${i}',true`;
      } else {
        staffControls = `<label>Verifier</label><select id="co_c1_${i}">${sopt1(aids[0]||"")}</select>`;
        saveArgs = `'co_c1_${i}',null,false`;
      }
      // A completed card starts a new set — give it a little top spacing so each
      // event's completed+verified pair reads as one group.
      const setStyle = multi ? ' style="border-top:3px solid #cfe8d6;margin-top:16px"' : '';
      return `<div class="card"${setStyle}><strong>${evName}${roleLabel}</strong>
        <div class="muted">${esc(WDFULL[o.weekday]||o.weekday)} ${esc(o.date)} ${esc(o.time||"")} • ${esc(o.status)} • ${esc((o.assignee_names||[]).join(", ")||"—")}</div>
        <label>Date</label><input type="date" id="co_date_${i}" value="${esc(o.date)}"/>
        <label>Post time (24h)</label><input type="time" id="co_time_${i}" value="${esc(o.time||"")}"/>
        <label>Deadline (24h)</label><input type="time" id="co_cut_${i}" value="${esc(o.cutoff_time||"")}"/>
        ${staffControls}
        <button class="ghost" onclick="saveCleanOccurrence('${esc(o.instance_id)}','co_date_${i}','co_time_${i}','co_cut_${i}',${saveArgs})">💾 Save</button></div>`;
    };
    const insts = data.instances || [];
    const thisWeek = insts.filter(o => (o.week || "this") === "this");
    const upcoming = insts.filter(o => o.week === "upcoming");

    h += `<div class="card" style="background:#fff7f0"><h2>📅 This week</h2>
      <p class="sub">Change a date or the staff for a single occurrence (e.g. a holiday).
        Moving a clean day moves its verify day too — or change just the verify date on its
        own (e.g. the shop is closed, so someone verifies on the next open day).</p></div>`;
    if (!thisWeek.length) {
      h += `<div class="card"><p class="sub">Nothing generated for this week. Assign
        cleaners/verifier in the schedule below and occurrences will appear here.</p></div>`;
    }
    thisWeek.forEach((o, i) => { h += occCard(o, `tw${i}`); });

    h += `<div class="card" style="background:#f4f8ff"><h2>🗓️ Upcoming</h2>
      <p class="sub">The next cleanings. Set their date and staff ahead of time — handy for
        holiday weeks.</p></div>`;
    if (!upcoming.length) {
      h += `<div class="card"><p class="sub">No upcoming cleanings generated yet.</p></div>`;
    }
    upcoming.forEach((o, i) => { h += occCard(o, `up${i}`); });

    // ---- Official schedule ----
    h += `<div class="card" style="background:#eafaf0"><h2>⭐ Official cleaning schedule</h2></div>`;
    data.events.forEach(e => {
      const id = e.event_id;
      h += `<div class="card"><strong>${esc(e.label||"Cleaning event")}</strong>
        <label>Name</label><input id="ce_label_${id}" value="${esc(e.label||"")}"/>
        <p class="sub" style="margin-top:8px;font-weight:700">🧹 Clean step — cleaners send the completed sheet</p>
        <label>Day</label><select id="ce_cwd_${id}">${wopt(e.clean_weekday)}</select>
        <label>Time (24h)</label><input id="ce_ct_${id}" value="${esc(e.clean_time||"")}"/>
        <label>Reminder times (comma)</label><input id="ce_crem_${id}" value="${esc(e.clean_reminder_times||"")}"/>
        <label>Cutoff</label><input id="ce_ccut_${id}" value="${esc(e.clean_cutoff||"")}"/>
        <label>Cleaner 1</label><select id="ce_c1_${id}">${sopt1((e.cleaner_staff_ids||[])[0]||"")}</select>
        <label>Cleaner 2</label><select id="ce_c2_${id}">${sopt1((e.cleaner_staff_ids||[])[1]||"")}</select>
        <p class="sub" style="margin-top:8px;font-weight:700">🔎 Verify step — next day</p>
        <label>Day</label><select id="ce_vwd_${id}">${wopt(e.verify_weekday)}</select>
        <label>Time (24h)</label><input id="ce_vt_${id}" value="${esc(e.verify_time||"")}"/>
        <label>Reminder times (comma)</label><input id="ce_vrem_${id}" value="${esc(e.verify_reminder_times||"")}"/>
        <label>Cutoff</label><input id="ce_vcut_${id}" value="${esc(e.verify_cutoff||"")}"/>
        <label>Verifier</label><select id="ce_vst_${id}">${sopt1(e.verifier_staff_id)}</select>
        <button class="ghost" onclick="saveCleanEvent('${esc(id)}')">💾 Save</button>
        <button class="ghost" onclick="deleteCleanEvent('${esc(id)}')">🗑 Remove</button></div>`;
    });

    // ---- Add event ----
    h += `<div class="card"><h2>➕ Add a cleaning event</h2>
      <label>Name</label><input id="nce_label" placeholder="e.g. Thursday cleaning"/>
      <p class="sub" style="margin-top:8px;font-weight:700">🧹 Clean step</p>
      <label>Day</label><select id="nce_cwd">${wopt("THU")}</select>
      <label>Time</label><input id="nce_ct" placeholder="14:00"/>
      <label>Reminder times</label><input id="nce_crem" placeholder="14:30"/>
      <label>Cutoff</label><input id="nce_ccut" placeholder="16:00"/>
      <label>Cleaner 1</label><select id="nce_c1">${sopt1("")}</select>
      <label>Cleaner 2</label><select id="nce_c2">${sopt1("")}</select>
      <p class="sub" style="margin-top:8px;font-weight:700">🔎 Verify step (next day)</p>
      <label>Day</label><select id="nce_vwd">${wopt("FRI")}</select>
      <label>Time</label><input id="nce_vt" placeholder="14:00"/>
      <label>Reminder times</label><input id="nce_vrem" placeholder="14:30"/>
      <label>Cutoff</label><input id="nce_vcut" placeholder="16:00"/>
      <label>Verifier</label><select id="nce_vst">${sopt1("")}</select>
      <button onclick="addCleanEvent()">➕ Add event</button></div>`;
    app.innerHTML = h;
  },

  /* -------------------------------------------------------- REMINDERS */
  async reminders(app) {
    const data = await api(`/api/admin/reminders`);
    REM_ROLES = data.roles;         // ["opener","closer","both","peak","group"]
    REM_WEEKDAYS = data.weekdays;   // ["MON",...]
    let h = `<h1>Shift Reminders</h1>
      <div class="card" style="background:#f4f8ff">
        <p class="sub">Nudges posted to the staff group at set times (no photo, nothing to
          submit). Each time slot tags whoever's on shift for that role — the bot knows from
          the schedule. Use it for the Daily Shop Checklist (3/5/7/9 PM) or anything else.</p>
        ${data.reminders.length ? "" : `<button class="secondary" onclick="seedShopChecklist()">✨ Create the Daily Shop Checklist reminder (3/5/7/9 PM)</button>`}
      </div>`;
    data.reminders.forEach(r => h += reminderCard(r));
    // Add-new card.
    h += `<div class="card"><h2>➕ Add a reminder</h2>
      <label>Title</label><input id="nr_title" placeholder="e.g. Daily Shop Checklist"/>
      <label>Message</label><input id="nr_msg" placeholder="Please fill in the shop checklist for this hour."/>
      <label>Days</label>${daysPicker("nr")}
      <label>Times &amp; who to tag</label><div id="slots_nr"></div>
      <button class="ghost" onclick="addSlot('nr')">➕ Add a time</button>
      <button onclick="addReminder()">➕ Create reminder</button></div>`;
    app.innerHTML = h;
    // Render existing slots + seed one blank slot for the new-reminder form.
    data.reminders.forEach(r => (r.slots || []).forEach(s => addSlot(r.reminder_id, s.time, s.role)));
    addSlot("nr", "15:00", "opener");
  },

  /* -------------------------------------------------- ASSIGNMENTS (Tasks) */
  async assignments(app) {
    const data = await api(`/api/admin/assignments`);
    const staff = data.staff;
    const opts = staff.map(s =>
      `<option value="${esc(s["Staff ID"])}">${esc(s["Staff Name"])}</option>`).join("");
    const todayStr = new Date().toISOString().slice(0, 10);

    let h = `<h1>Staff Tasks</h1>
      <p class="sub">Assign ad-hoc tasks (not part of opening/closing). The card posts
        to the group 15 min before it's due; staff complete it with a photo, then
        get reminders every 2 hours until done.</p>
      <div class="card"><h2>➕ Assign a task</h2>
        <label>Staff</label><select id="a_staff">${opts}</select>
        <label>Task</label><input id="a_title" placeholder="e.g. Restock the Biscoff display"/>
        <label>Due date</label><input id="a_date" type="date" value="${todayStr}"/>
        <label>Due time (optional)</label><input id="a_time" type="time"/>
        <label>Repeat</label>
        <select id="a_rec">
          <option value="">Does not repeat</option>
          <option value="days:1">Every day</option>
          <option value="weekly">Every week (same weekday)</option>
          <option value="days:3">Every 3 days</option>
          <option value="days:7">Every 7 days</option>
        </select>
        <button onclick="assignTask()">➕ Assign Task</button></div>`;

    const open = data.assignments.filter(a => a.Status === "Open");
    const done = data.assignments.filter(a => a.Status === "Done");
    h += `<h2>Open (${open.length})</h2>`;
    if (!open.length) h += `<p class="muted">No open tasks.</p>`;
    open.forEach(a => {
      const due = a["Due Date"] ? `${esc(a["Due Date"])}${a["Due Time"] ? " " + esc(a["Due Time"]) : ""}` : "no date";
      const rep = a["Recurrence Rule"] ? ` · 🔁 ${esc(a["Recurrence Rule"])}` : "";
      h += `<div class="card"><div class="row"><strong>${esc(a.Title)}</strong>
        <span class="pill">Open</span></div>
        <div class="muted">👤 ${esc(a["Assigned Staff Name"])} · 📅 ${due}${rep}</div>
        <button class="ghost" onclick="cancelAssignment('${esc(a["Assignment ID"])}')">🗑 Cancel</button></div>`;
    });
    if (done.length) {
      h += `<h2>Recently done (${done.length})</h2>`;
      done.slice(0, 10).forEach(a => {
        h += `<div class="card"><div class="row"><strong>${esc(a.Title)}</strong>
          <span class="pill ok">Done ✅</span></div>
          <div class="muted">👤 ${esc(a["Assigned Staff Name"])}</div></div>`;
      });
    }
    app.innerHTML = h;
  },

  /* -------------------------------------------------------------- STAFF */
  async staff(app) {
    const d = await api(`/api/admin/staff`);
    let h = `<h1>Staff</h1>`;
    if (d.duplicates.length) h += `<div id="error" style="display:block">Duplicate active Telegram IDs: ${d.duplicates.join(", ")}</div>`;
    d.staff.forEach(s => {
      const id = esc(s["Staff ID"]);
      h += `<div class="card"><div class="row"><strong>${esc(s["Staff Name"])}</strong>
        <span class="pill ${isTrue(s.Active)?"ok":"warn"}">${esc(s.Role)} · ${isTrue(s.Active)?"Active":"Inactive"}</span></div>
        <div class="muted">Bot started: ${isTrue(s["Private Bot Started"])?"yes ✅":"no ⚠️"}</div>
        <label>Name</label><input id="en_${id}" value="${esc(s["Staff Name"])}"/>
        <label>Telegram User ID</label><input id="et_${id}" inputmode="numeric" value="${esc(s["Telegram User ID"])}"/>
        <label>Username (for @tagging, optional)</label><input id="eu_${id}" value="${esc(s["Telegram Username"])}" placeholder="without the @"/>
        <button onclick="saveStaff('${id}')">💾 Save Changes</button>
        <button class="ghost" onclick="assignOIC('${id}')">Make Store OIC</button>
        ${isTrue(s.Active)?`<button class="ghost" onclick="deactivate('${id}')">Set Inactive</button>`
                          :`<button class="ghost" onclick="reactivate('${id}')">Set Active</button>`}</div>`;
    });
    h += `<div class="card"><h2>➕ Add staff</h2>
      <label>Name</label><input id="ns_name"/>
      <label>Telegram User ID (they get this from /start)</label><input id="ns_tg" inputmode="numeric"/>
      <label>Username (optional, without @)</label><input id="ns_user"/>
      <label>Role</label><select id="ns_role"><option>Staff</option><option>Store OIC</option></select>
      <button onclick="addStaff()">Add Staff</button>
      <p class="muted">Tip: ask each staff to message the bot <b>/start</b> — it replies with their Telegram ID to paste here.</p></div>`;
    app.innerHTML = h;
  },

  /* --------------------------------------------------------- CHECKLISTS */
  async checklists(app) {
    const types = ["Opening Check", "Opener Handover", "Closing Check"];
    let h = `<h1>Checklists</h1><p class="sub">Edit a name/type, reorder, or delete. Changes apply to <b>future</b> tasks only.</p>`;
    for (const t of types) {
      const d = await api(`/api/admin/checklists?type=${encodeURIComponent(t)}`);
      h += `<h2>${esc(t)}</h2>`;
      d.items.forEach(it => {
        const id = esc(it["Item ID"]);
        h += `<div class="card">
          <label>Item name</label><input id="in_${id}" value="${esc(it["Item Name"])}"/>
          <label>Type</label>${typeSelect("ity_"+id, it["Item Type"])}
          <label>Sort order</label><input id="iso_${id}" inputmode="numeric" value="${esc(it["Sort Order"])}"/>
          <label><input type="checkbox" id="ir_${id}" ${isTrue(it.Required)?"checked":""} style="width:auto"/> Required</label>
          <label><input type="checkbox" id="ia_${id}" ${isTrue(it.Active)?"checked":""} style="width:auto"/> Active</label>
          <button onclick="saveItem('${id}')">💾 Save</button>
          <button class="ghost" onclick="deleteItem('${id}','${esc(it["Item Name"])}')">🗑 Delete</button>
        </div>`;
      });
      h += `<div class="card"><h2>➕ Add to ${esc(t)}</h2>
        <label>Item name</label><input id="ni_${esc(t)}"/>
        <label>Type</label>${typeSelect("nt_"+esc(t), "Attestation")}
        <label><input type="checkbox" id="nr_${esc(t)}" checked style="width:auto"/> Required</label>
        <button onclick="addItem('${esc(t)}')">Add item</button></div>`;
    }
    app.innerHTML = h;
  },

  /* ------------------------------------------------------------ TIMING */
  async timing(app) {
    const d = await api(`/api/admin/timing`);
    const rows = d.timing || [];
    const find = (ct, dt) => rows.find(r => r["Checklist Type"] === ct && r["Day Type"] === dt) || {};
    const timeCard = (ct, dt, dflt, bg, note) => {
      const r = find(ct, dt);
      return `<div class="card"${bg ? ` style="background:${bg}"` : ""}><strong>${esc(ct)} — ${esc(dt)}</strong>
        <label>Release ${note || ""}</label><input id="rl_${ct}_${dt}" value="${esc(r["Release Time"] || dflt.rl)}"/>
        <label>Staff reminders (comma, 24h e.g. 23:15)</label><input id="rm_${ct}_${dt}" value="${esc(r["Staff Reminder Times"] ?? dflt.rm)}"/>
        <label>OIC escalation</label><input id="es_${ct}_${dt}" value="${esc(r["OIC Escalation Time"] || dflt.es)}"/>
        <label>Cutoff</label><input id="co_${ct}_${dt}" value="${esc(r["Cutoff Time"] || dflt.co)}"/>
        <button class="ghost" onclick="saveTiming('${esc(ct)}','${esc(dt)}')">💾 Save ${esc(ct)} (${esc(dt)})</button></div>`;
    };
    let h = `<h1>Timing (Asia/Manila)</h1>
      <div class="card" style="background:#fff7f0"><p class="sub">⏰ All times are <b>24-hour</b>:
        11:15 PM = <b>23:15</b>, 1:00 AM = <b>01:00</b>. Reminders apply to the row whose
        <b>Day Type</b> matches the date (Weekend = Sat/Sun), so set them on the right row
        (or on all rows for that checklist).</p></div>`;

    // ---- Shift B (half day) timing ----
    h += `<div class="card" style="background:#fff0f6"><h2>🌓 Shift B (half day) timing</h2>
      <p class="sub">Used on days you set to <b>Shift B</b>. The Opening <b>release</b> is
      overridden by that day's <b>Duty start</b> (Schedule tab) — but the reminders, escalation
      and <b>cutoff</b> below still apply. Closing uses these times as-is. Handover doesn't run on Shift B.</p></div>`;
    h += timeCard("Opening Check", "Shift B",
      { rl: "16:00", rm: "", es: "17:30", co: "18:00" }, "#fff0f6",
      `<span class="sub">(Duty start overrides this)</span>`);
    h += timeCard("Closing Check", "Shift B",
      { rl: "22:00", rm: "23:00", es: "23:45", co: "00:30" }, "#fff0f6", "");

    // ---- Normal timing (everything that isn't a Shift B row) ----
    h += `<div class="card"><h2>Normal timing</h2></div>`;
    rows.filter(r => r["Day Type"] !== "Shift B").forEach(r => {
      h += `<div class="card"><strong>${esc(r["Checklist Type"])} (${esc(r["Day Type"])})</strong>
        <label>Release</label><input id="rl_${r["Checklist Type"]}_${r["Day Type"]}" value="${esc(r["Release Time"])}"/>
        <label>Staff reminders (comma, 24h e.g. 23:15)</label><input id="rm_${r["Checklist Type"]}_${r["Day Type"]}" value="${esc(r["Staff Reminder Times"])}"/>
        <label>OIC escalation</label><input id="es_${r["Checklist Type"]}_${r["Day Type"]}" value="${esc(r["OIC Escalation Time"])}"/>
        <label>Cutoff</label><input id="co_${r["Checklist Type"]}_${r["Day Type"]}" value="${esc(r["Cutoff Time"])}"/>
        <button class="ghost" onclick="saveTiming('${esc(r["Checklist Type"])}','${esc(r["Day Type"])}')">Save</button></div>`;
    });
    app.innerHTML = h;
  },

  /* ---------------------------------------------------------- EVIDENCE */
  async evidence(app) {
    const d = await api(`/api/admin/evidence?date=${today()}`);
    let h = `<h1>Evidence — ${esc(d.date)}</h1>
      <button class="secondary" onclick="sendEvidence('${esc(d.date)}')">📤 Send All Here</button>`;
    if (!d.evidence.length) h += `<p class="muted">No evidence yet.</p>`;
    d.evidence.forEach(e => {
      h += `<div class="card">
        <img class="preview" src="${evidenceUrl(e.image_url)}" loading="lazy"/>
        <div class="muted">${esc(e.checklist_type)} • ${esc(e.uploader)} (${esc(e.uploader_role)})
          ${e.is_recovery?"• OIC Recovery":""}</div>
        <div class="muted">${esc(e.capture_source)} • ${esc(e.metadata_result)}
          ${e.possible_duplicate?'<span class="pill bad">duplicate?</span>':""}
          ${e.review_status?('<span class="pill warn">'+esc(e.review_status)+'</span>'):""}</div></div>`;
    });
    app.innerHTML = h;
  },

  /* -------------------------------------------------------- RECOVERIES */
  async recoveries(app) {
    const d = await api(`/api/admin/recoveries?date=${today()}`);
    let h = `<h1>Recoveries — ${esc(today())}</h1>`;
    if (!d.recoveries.length) h += `<p class="muted">No recoveries.</p>`;
    d.recoveries.forEach(r => {
      h += `<div class="card"><strong>${esc(r["Original Assigned Staff Name"])}</strong>
        <div class="muted">Recovered by ${esc(r["OIC Name"])} • ${esc(r["Recovery Submitted At"])}</div>
        <div class="muted">Reason: ${esc(r["Recovery Reason"])}</div></div>`;
    });
    app.innerHTML = h;
  },

  /* ------------------------------------------------------------ REVIEWS */
  async reviews(app) {
    const d = await api(`/api/admin/reviews`);
    let h = `<h1>OIC Reviews</h1>`;
    if (!d.reviews.length) h += `<p class="muted">Nothing pending. 🎉</p>`;
    d.reviews.forEach(r => {
      h += `<div class="card"><strong>${esc(r["Review Reason"])}</strong>
        <div class="muted">Task ${esc(r["Task ID"])} • ${esc(r["Requested At"])}</div></div>`;
    });
    app.innerHTML = h;
  },

  /* ------------------------------------------------------ ANNOUNCEMENTS */
  async announcements(app) {
    app.innerHTML = `<h1>Announcements</h1>
      <div class="card"><label>Message</label><textarea id="annMsg"></textarea>
      <button onclick="sendAnnounce()">Post to Staff Group</button></div>`;
  },

  /* ------------------------------------------------------------ REPORTS */
  async reports(app) {
    const d = await api(`/api/admin/report`);
    app.innerHTML = `<h1>Weekly Report</h1>
      <div class="card" style="white-space:pre-wrap">${d.text.replace(/<[^>]+>/g,"")}</div>`;
  },

  /* ----------------------------------------------------------- SETTINGS */
  async settings(app) {
    const d = await api(`/api/admin/settings`);
    let h = `<h1>Settings</h1><div class="card">`;
    Object.entries(d.settings).forEach(([k, v]) => {
      h += `<label>${esc(k)}</label><input id="set_${k}" value="${esc(v)}"/>`;
    });
    h += `<button onclick="saveSettings(${JSON.stringify(Object.keys(d.settings))})">Save Settings</button></div>`;
    app.innerHTML = h;
  },

  /* --------------------------------------------------------------- TEST */
  async test(app) {
    app.innerHTML = `<h1>Test Mode</h1>
      <button class="secondary" onclick="runTest('release')">Release Today's Tasks</button>
      <button class="secondary" onclick="runTest('summary')">Send Today's Summary</button>
      <button class="secondary" onclick="runTest('goodmorning')">Post "Good Morning" Recap to Group</button>
      <button class="secondary" onclick="runTest('weekly')">Send Weekly Report</button>`;
  },
};

/* --------------------------------------------------------------- actions */
async function saveSched(date) {
  await api(`/api/admin/schedule`, { method: "POST", body: {
    date, status: val(`st_${date}`),
    opener_staff_id: val(`op_${date}`), closer_staff_id: val(`cl_${date}`),
    closing_peak_staff_id: val(`pk_${date}`),
    shift_mode: val(`sh_${date}`), duty_start: val(`ds_${date}`) } });
  toast("Saved " + date);
  go("schedule");  // re-render so Shift B styling + fields reflect the save
}
async function saveOfficial(wd) {
  await api(`/api/admin/official-schedule`, { method: "POST", body: {
    weekday: wd,
    opener_staff_id: val(`oop_${wd}`), closer_staff_id: val(`ocl_${wd}`),
    closing_peak_staff_id: val(`opk_${wd}`) } });
  toast("Saved official " + wd);
}
async function addWeekly() {
  const title = val("nw_title");
  if (!title) { toast("Enter a title."); return; }
  await api(`/api/admin/weekly`, { method: "POST", body: {
    action: "add", title, instructions: val("nw_instr"),
    weekday: val("nw_day"), time: val("nw_time"),
    reminder_times: val("nw_rem"), cutoff_time: val("nw_cut"),
    default_doer_staff_id: val("nw_doer"),
    requires_verification: document.getElementById("nw_verify").checked } });
  toast("✅ Weekly task added");
  go("weekly");
}
async function saveWeekly(id) {
  await api(`/api/admin/weekly`, { method: "POST", body: {
    action: "update", weekly_id: id,
    title: val(`wt_title_${id}`), instructions: val(`wt_instr_${id}`),
    weekday: val(`wt_day_${id}`), time: val(`wt_time_${id}`),
    reminder_times: val(`wt_rem_${id}`), cutoff_time: val(`wt_cut_${id}`),
    default_doer_staff_id: val(`wt_doer_${id}`),
    requires_verification: document.getElementById(`wt_verify_${id}`).checked } });
  toast("Saved");
  go("weekly");
}
async function deleteWeekly(id) {
  if (!confirm("Remove this weekly task? Past records stay in the sheet.")) return;
  await api(`/api/admin/weekly`, { method: "POST", body: { action: "delete", weekly_id: id } });
  toast("Removed");
  go("weekly");
}
async function saveWeeklyOverride(iid) {
  await api(`/api/admin/weekly/override`, { method: "POST", body: {
    instance_id: iid, doer_staff_id: val(`wi_${iid}`) } });
  toast("Doer updated for this week");
}

/* -------------------------------------------------------- CLEANING UI */
function _twoVals(id1, id2) {
  // Read two single-select dropdowns, drop blanks, drop duplicates.
  const out = [];
  [id1, id2].forEach(id => {
    const v = id ? val(id) : "";
    if (v && !out.includes(v)) out.push(v);
  });
  return out;
}
function _cleanEventBody(suffix) {
  // suffix "" for add-form ids (nce_*), or the event id for edit ids (ce_*_<id>).
  const g = (base) => suffix === "" ? `nce_${base}` : `ce_${base}_${suffix}`;
  return {
    label: val(g("label")),
    clean_weekday: val(g("cwd")), clean_time: val(g("ct")),
    clean_reminder_times: val(g("crem")), clean_cutoff: val(g("ccut")),
    cleaner_staff_ids: _twoVals(g("c1"), g("c2")),
    verify_weekday: val(g("vwd")), verify_time: val(g("vt")),
    verify_reminder_times: val(g("vrem")), verify_cutoff: val(g("vcut")),
    verifier_staff_id: val(g("vst")),
  };
}
async function saveCleanEvent(id) {
  await api(`/api/admin/cleaning`, { method: "POST",
    body: { action: "update", event_id: id, ..._cleanEventBody(id) } });
  toast("Saved ✅"); go("cleaning");
}
async function addCleanEvent() {
  if (!val("nce_label")) { toast("Enter a name."); return; }
  await api(`/api/admin/cleaning`, { method: "POST",
    body: { action: "add", ..._cleanEventBody("") } });
  toast("Added ✅"); go("cleaning");
}
async function deleteCleanEvent(id) {
  if (!confirm("Remove this cleaning event? This week's occurrences stay.")) return;
  await api(`/api/admin/cleaning`, { method: "POST", body: { action: "delete", event_id: id } });
  toast("Removed"); go("cleaning");
}
async function saveCleanOccurrence(iid, dateId, timeId, cutId, c1Id, c2Id, multi) {
  const staff_ids = multi ? _twoVals(c1Id, c2Id) : (val(c1Id) ? [val(c1Id)] : []);
  await api(`/api/admin/cleaning/occurrence`, { method: "POST",
    body: { instance_id: iid, date: val(dateId), time: val(timeId),
            cutoff: val(cutId), staff_ids } });
  toast("Updated for this week ✅"); go("cleaning");
}

/* -------------------------------------------------------- REMINDERS UI */
function daysPicker(prefix, selected) {
  const sel = selected && selected.length ? selected : REM_WEEKDAYS;  // empty = every day
  const names = { MON:"Mon", TUE:"Tue", WED:"Wed", THU:"Thu", FRI:"Fri", SAT:"Sat", SUN:"Sun" };
  return `<div class="days">${REM_WEEKDAYS.map(d =>
    `<label style="display:inline-block;width:auto;margin-right:10px;font-weight:500">
       <input type="checkbox" data-day="${prefix}" value="${d}" style="width:auto" ${sel.includes(d)?"checked":""}/> ${names[d]}</label>`).join("")}</div>`;
}
function roleSelect(role) {
  return `<select data-slotrole style="width:auto;display:inline-block">${REM_ROLES.map(r =>
    `<option value="${r}" ${r===role?"selected":""}>${esc(ROLE_LABEL[r]||r)}</option>`).join("")}</select>`;
}
function addSlot(prefix, time, role) {
  const box = document.getElementById(`slots_${prefix}`);
  if (!box) return;
  const row = document.createElement("div");
  row.className = "row"; row.style.marginTop = "6px";
  row.innerHTML = `<input type="time" data-slottime value="${esc(time||"")}" style="width:auto;display:inline-block"/>
    ${roleSelect(role||"both")}
    <button class="ghost" style="width:auto;padding:8px 12px;margin:0" onclick="this.parentNode.remove()">✕</button>`;
  box.appendChild(row);
}
function collectSlots(prefix) {
  const box = document.getElementById(`slots_${prefix}`);
  const out = [];
  if (box) box.querySelectorAll(".row").forEach(r => {
    const time = r.querySelector("[data-slottime]").value.trim();
    const role = r.querySelector("[data-slotrole]").value;
    if (time) out.push({ time, role });
  });
  return out;
}
function collectDays(prefix) {
  const out = [];
  document.querySelectorAll(`[data-day="${prefix}"]`).forEach(cb => { if (cb.checked) out.push(cb.value); });
  return out;
}
function reminderCard(r) {
  const p = r.reminder_id;
  return `<div class="card">
    <div class="row"><strong>⏰ ${esc(r.title||"Reminder")}</strong>
      <button class="ghost" style="width:auto;padding:8px 12px;margin:0"
        onclick="toggleReminder('${p}', ${!r.active})">${r.active ? "🟢 On" : "⚪️ Off"}</button></div>
    <label>Title</label><input id="rt_${p}" value="${esc(r.title||"")}"/>
    <label>Message</label><input id="rm_${p}" value="${esc(r.message||"")}"/>
    <label>Days</label>${daysPicker(p, r.days)}
    <label>Times &amp; who to tag</label><div id="slots_${p}"></div>
    <button class="ghost" onclick="addSlot('${p}')">➕ Add a time</button>
    <button class="ghost" onclick="saveReminder('${p}')">💾 Save</button>
    <button class="ghost" onclick="deleteReminder('${p}')">🗑 Remove</button>
  </div>`;
}
async function addReminder() {
  const title = val("nr_title");
  if (!title) { toast("Enter a title."); return; }
  const slots = collectSlots("nr");
  if (!slots.length) { toast("Add at least one time."); return; }
  await api(`/api/admin/reminders`, { method: "POST", body: {
    action: "add", title, message: val("nr_msg"),
    days: collectDays("nr"), slots, active: true } });
  toast("✅ Reminder created");
  go("reminders");
}
async function saveReminder(id) {
  const slots = collectSlots(id);
  if (!slots.length) { toast("Add at least one time."); return; }
  await api(`/api/admin/reminders`, { method: "POST", body: {
    action: "update", reminder_id: id, title: val(`rt_${id}`), message: val(`rm_${id}`),
    days: collectDays(id), slots } });  // on/off unchanged (use the toggle button)
  toast("Saved");
}
async function toggleReminder(id, active) {
  await api(`/api/admin/reminders`, { method: "POST", body: { action: "toggle", reminder_id: id, active } });
  go("reminders");
}
async function deleteReminder(id) {
  if (!confirm("Remove this reminder?")) return;
  await api(`/api/admin/reminders`, { method: "POST", body: { action: "delete", reminder_id: id } });
  toast("Removed");
  go("reminders");
}
async function seedShopChecklist() {
  await api(`/api/admin/reminders`, { method: "POST", body: {
    action: "add", title: "Daily Shop Checklist",
    message: "Reminder: please fill in the Daily Shop Checklist for this hour. 📋",
    days: [], active: true,
    slots: [{ time: "15:00", role: "opener" }, { time: "17:00", role: "closer" },
            { time: "19:00", role: "opener" }, { time: "21:00", role: "closer" }] } });
  toast("✅ Daily Shop Checklist reminder created");
  go("reminders");
}
async function notifyAssignment(date) {
  await api(`/api/admin/notify-assignment`, { method: "POST", body: { date } });
  toast("📢 Notified staff group");
}
function setAdminDate(v) {
  ADMIN_DATE = v || null;
  go("today");
}
function setTimelineDate(v) {
  TL_DATE = v || null;
  go("timeline");
}
async function announceEvent(kind, ref, date) {
  try {
    const r = await api(`/api/admin/timeline/announce`, { method: "POST", body: { kind, ref, date } });
    toast(r.message || "Sent to the group ✅");
    go("timeline");  // refresh so the row flips to "Sent"
  } catch (e) { toast(e.message || "Could not send to the group"); }
}
async function toggleEvent(kind, ref, date, skip) {
  try {
    await api(`/api/admin/timeline/skip`, { method: "POST", body: { kind, ref, date, skip } });
    toast(skip ? "Turned OFF for today 🔕" : "Turned back ON 🔔");
    go("timeline");
  } catch (e) { toast(e.message || "Could not update"); }
}
async function reassignEvent(kind, ref, date, announce, selId) {
  const sel = document.getElementById(selId);
  const staff_id = sel ? sel.value : "";
  if (!staff_id) { toast("Pick a staff member first."); return; }
  try {
    const r = await api(`/api/admin/timeline/reassign`, { method: "POST",
      body: { kind, ref, date, staff_id, announce } });
    toast(r.message || "Reassigned ✅");
    go("timeline");  // refresh so the new name + status show
  } catch (e) { toast(e.message || "Could not reassign"); }
}
async function reannounce(taskId) {
  try {
    const r = await api(`/api/admin/task/${encodeURIComponent(taskId)}/reannounce`, { method: "POST" });
    toast(r.message || "Posted to the group ✅");
  } catch (e) { toast(e.message || "Could not post to the group"); }
}
async function taskReview(taskId) {
  try {
    const r = await api(`/api/admin/task/${encodeURIComponent(taskId)}/review`, { method: "POST" });
    toast(r.message || "Sent to your chat ✅");
  } catch (e) { toast(e.message || "Could not send"); }
}
async function requestReupload(taskId) {
  if (!confirm("Ask the assigned staff to re-upload a clear photo in the group chat?")) return;
  try {
    const r = await api(`/api/admin/task/${encodeURIComponent(taskId)}/request-reupload`, { method: "POST" });
    toast(r.message || "Asked in the group 📸");
  } catch (e) { toast(e.message || "Could not post to the group"); }
}
async function nudgeTask(taskId) {
  try {
    const r = await api(`/api/admin/task/${encodeURIComponent(taskId)}/nudge`, { method: "POST" });
    toast(r.message || "📣 Nudged the group");
  } catch (e) { toast(e.message || "Could not nudge the group"); }
}
async function clearTask(taskId) {
  if (!confirm("Mark this checklist as Not Submitted and clear it? This also repairs a damaged record.")) return;
  try {
    const r = await api(`/api/admin/task/${encodeURIComponent(taskId)}/clear`, { method: "POST" });
    toast(r.message || "Cleared ✅");
    go("today");
  } catch (e) { toast(e.message || "Could not clear this record"); }
}
function completeAsAdmin(taskId) {
  // Open the SAME checklist form the staff use, for this task. The admin is
  // authorised server-side (is_admin bypass) and recorded as the submitter.
  window.location.href = "/static/staff/index.html?startapp=" + encodeURIComponent(taskId);
}
async function assignTask() {
  const title = val("a_title");
  if (!title) { toast("Enter a task title."); return; }
  await api(`/api/admin/assignments`, { method: "POST", body: {
    action: "add", staff_id: val("a_staff"), title,
    due_date: val("a_date"), due_time: val("a_time"),
    recurrence_rule: val("a_rec") } });
  toast("✅ Task assigned — it'll post to the group 15 min before it's due");
  go("assignments");
}
async function cancelAssignment(id) {
  await api(`/api/admin/assignments`, { method: "POST", body: { action: "cancel", assignment_id: id } });
  toast("Cancelled");
  go("assignments");
}
async function copyWeek() {
  const s = new Date(); const src = s.toISOString().slice(0,10);
  s.setDate(s.getDate()+7); const tgt = s.toISOString().slice(0,10);
  const r = await api(`/api/admin/copyweek`, { method: "POST", body: { source_start: src, target_start: tgt } });
  toast(`Copied ${r.copied.length}, skipped ${r.skipped.length}`);
}
async function markClosed(date) {
  await api(`/api/admin/schedule`, { method: "POST", body: { date, status: "CLOSED" } });
  toast("Marked closed"); go("today");
}
async function addStaff() {
  await api(`/api/admin/staff`, { method: "POST", body: { action: "add",
    name: val("ns_name"), telegram_user_id: val("ns_tg"),
    username: val("ns_user"), role: val("ns_role") } });
  go("staff");
}
async function saveStaff(id) {
  await api(`/api/admin/staff`, { method:"POST", body:{ action:"update", staff_id:id, changes:{
    "Staff Name": val("en_"+id),
    "Telegram User ID": val("et_"+id),
    "Telegram Username": val("eu_"+id).replace(/^@/, "")
  }}});
  toast("Saved ✅"); go("staff");
}
async function reactivate(id) { await api(`/api/admin/staff`, { method:"POST", body:{action:"update", staff_id:id, changes:{"Active":"TRUE","Date Deactivated":""}}}); go("staff"); }
async function deactivate(id) { await api(`/api/admin/staff`, { method:"POST", body:{action:"deactivate", staff_id:id}}); go("staff"); }
async function assignOIC(id) { await api(`/api/admin/staff`, { method:"POST", body:{action:"assign_oic", staff_id:id}}); toast("OIC assigned"); go("staff"); }
const ITEM_TYPES = ["Attestation", "Live Camera Photo", "Gallery Screenshot", "Number Entry", "Short Text Entry"];
function typeSelect(id, current) {
  return `<select id="${id}">` + ITEM_TYPES.map(t =>
    `<option ${t===current?"selected":""}>${t}</option>`).join("") + `</select>`;
}
async function saveItem(id) {
  await api(`/api/admin/checklists`, { method:"POST", body:{ action:"update", item_id:id, changes:{
    "Item Name": val("in_"+id),
    "Item Type": val("ity_"+id),
    "Sort Order": val("iso_"+id) || "0",
    "Required": document.getElementById("ir_"+id).checked ? "TRUE" : "FALSE",
    "Active": document.getElementById("ia_"+id).checked ? "TRUE" : "FALSE",
  }}});
  toast("Saved ✅"); go("checklists");
}
async function deleteItem(id, name) {
  if (!confirm(`Delete "${name}"? It will be removed from future checklists. Past records keep their own copy.`)) return;
  await api(`/api/admin/checklists`, { method:"POST", body:{action:"delete", item_id:id}});
  toast("Deleted 🗑"); go("checklists");
}
async function archiveItem(id) { await api(`/api/admin/checklists`, { method:"POST", body:{action:"archive", item_id:id}}); go("checklists"); }
async function addItem(type) {
  const name = val("ni_"+type);
  if (!name) { toast("Enter an item name first."); return; }
  await api(`/api/admin/checklists`, { method:"POST", body:{ action:"add",
    checklist_type:type, item_name:name, item_type: val("nt_"+type),
    required: document.getElementById("nr_"+type).checked }});
  toast("Added ✅"); go("checklists");
}
async function saveTiming(ct, dt) {
  await api(`/api/admin/timing`, { method:"POST", body:{
    checklist_type: ct, day_type: dt,
    release: val(`rl_${ct}_${dt}`), reminders: val(`rm_${ct}_${dt}`),
    escalation: val(`es_${ct}_${dt}`), cutoff: val(`co_${ct}_${dt}`) }});
  toast("Timing saved");
}
async function sendEvidence(date) { const r = await api(`/api/admin/send-evidence`, { method:"POST", body:{date}}); toast(`Sent ${r.sent} file(s) to your chat.`); }
async function sendAnnounce() { await api(`/api/admin/announce`, { method:"POST", body:{message: val("annMsg")}}); toast("Posted."); }
async function saveSettings(keys) {
  const settings = {}; keys.forEach(k => settings[k] = val(`set_${k}`));
  await api(`/api/admin/settings`, { method:"POST", body:{settings}}); toast("Saved.");
}
async function runTest(what) { await api(`/api/admin/test/${what}`, { method:"POST" }); toast("Done — check your chat."); }

/* ---------------------------------------------------------------- utils */
function val(id) { const e = document.getElementById(id); return e ? e.value.trim() : ""; }
function isTrue(v) { return String(v).toLowerCase() === "true" || v === true; }
function verifyLine(t) {
  // Two-tier verification state + any photo flags, shown per checklist.
  if (!t.submitted) return "";
  const flags = [];
  if (t.flag_blank) flags.push("⚫ blank/dark photo");
  if (t.flag_duplicate) flags.push("⚠️ possible duplicate");
  const flagStr = flags.length ? ` • ${flags.join(" • ")}` : "";
  let state;
  if (t.admin_verified_by) state = `✅ Final sign-off by ${esc(t.admin_verified_by)}`;
  else if (t.oic_verified_by) state = `👁 Verified by ${esc(t.oic_verified_by)} — awaiting your final sign-off`;
  else state = `🟡 Awaiting verification`;
  return `<div class="muted"><b>Verify:</b> ${state}${flagStr}</div>`;
}
function statusPill(s) {
  const map = { "Submitted On Time":"ok", "All Complete":"ok", "Pending":"warn",
    "Submitted Late":"warn", "Not Submitted":"bad", "Closed Day":"warn" };
  return `<span class="pill ${map[s]||"warn"}">${esc(s||"—")}</span>`;
}
function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g,
    c => ({ "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;" }[c]));
}
