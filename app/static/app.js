'use strict';

const $ = (s, root = document) => root.querySelector(s);
const $$ = (s, root = document) => Array.from(root.querySelectorAll(s));
const fmt = (n) => new Intl.NumberFormat('vi-VN').format(Math.round(Number(n) || 0));
const num = (v) => { const d = String(v ?? '').replace(/\D/g, ''); return d ? Number(d) : 0; };
const esc = (s) => String(s ?? '').replace(/[&<>"']/g,
  (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const fmtDate = (iso) => { if (!iso) return ''; const [y, m, d] = iso.split('-'); return `${d}/${m}/${y}`; };
const monthStart = (iso) => iso.slice(0, 8) + '01';
const signCls = (n) => (n > 0 ? 'pos' : n < 0 ? 'neg' : '');

async function api(path, opts = {}) {
  const init = { method: opts.method || 'GET', headers: {} };
  if (opts.body instanceof FormData) {
    init.body = opts.body;
  } else if (opts.body !== undefined) {
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(opts.body);
  }
  const res = await fetch(path, init);
  let data = null;
  try { data = await res.json(); } catch (_) { /* không phải JSON */ }
  if (!res.ok) throw new Error((data && data.error) || `Lỗi ${res.status}`);
  return data;
}

// Như api() nhưng không ném lỗi theo mã HTTP: trả { status, data } (dùng khi 400/500 có nội dung cần đọc)
async function apiRaw(path, body) {
  const res = await fetch(path, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}),
  });
  let data = null;
  try { data = await res.json(); } catch (_) { /* không phải JSON */ }
  // parsed = false: máy chủ không trả kết quả của phần mềm (ví dụ bị tắt giữa chừng)
  return { status: res.status, parsed: data !== null, data: data || { error: `Lỗi ${res.status}` } };
}

// Đã gửi lệnh thay đổi dữ liệu nhưng không nhận được kết quả: KHÔNG được nói là "không thay đổi"
const NO_RESULT = 'KHÔNG nhận được kết quả từ phần mềm, dữ liệu CÓ THỂ đã thay đổi. '
  + 'Kiểm tra lại số liệu; nếu sai, vào tab Sao lưu và khôi phục bản sao lưu mới nhất tạo ngay trước thao tác này.';

function setStatus(el, msg, ok = true) {
  el.textContent = msg;
  el.className = 'status ' + (ok ? 'ok' : 'err');
}

let META = null;
let lastCashSummary = null;
let TRANSFERS = [];
let MASTERCARD = [];
const loaders = {};

// ---------- Chuyển tab ----------
function showTab(name) {
  $$('#tabs button').forEach((b) => b.classList.toggle('active', b.dataset.tab === name));
  $$('.tab').forEach((s) => s.classList.toggle('active', s.id === 'tab-' + name));
  if (loaders[name]) loaders[name]().catch((e) => alert(e.message));
}
$$('#tabs button').forEach((b) => b.addEventListener('click', () => showTab(b.dataset.tab)));

// ---------- Điếm tiền ----------
function buildCashTable() {
  $('#cash-table tbody').innerHTML = META.menh_gia.map((m) => `
    <tr>
      <td>${fmt(m)}</td>
      <td><input type="number" min="0" step="1" class="qty num-in" data-menh="${m}" aria-label="Số tờ ${fmt(m)}"></td>
      <td class="num" data-sub="${m}">0</td>
    </tr>`).join('');
  $$('.qty').forEach((i) => i.addEventListener('input', previewCash));
  $('#cash-revenue').addEventListener('input', previewCash);
}

function countsFromInputs() {
  const c = {};
  $$('.qty').forEach((i) => { c[i.dataset.menh] = Math.max(0, parseInt(i.value || '0', 10) || 0); });
  return c;
}

function renderCashSummary(s) {
  const rows = [
    ['Doanh thu trong ngày', s.doanh_thu],
    ['− MasterCard', s.mastercard],
    ['− Chuyển khoản thường', s.ck_thuong],
    ['− CK ca khuya sau 24h', s.ck_sau24h],
    ['− Khách cọc công ty', s.ck_coc],
    ['− CK VAT công ty', s.ck_vat],
    ['= Tiền mặt phải nộp về', s.tien_mat_nop, 'strong'],
    ['Tổng tiền đã đếm', s.tong_dem],
    ['Dư (+) / Thiếu (−)', s.chenh_lech, 'strong ' + signCls(s.chenh_lech)],
    ['Phí phục vụ (MasterCard)', s.phi_phuc_vu],
  ];
  $('#cash-summary').innerHTML = rows.map(([label, value, cls]) =>
    `<tr class="${cls || ''}"><th>${esc(label)}</th><td class="num">${fmt(value)}</td></tr>`).join('');
}

// Xem trước ngay khi gõ số tờ (server vẫn là nguồn chính khi lưu)
function previewCash() {
  let tong = 0;
  $$('.qty').forEach((i) => {
    const sub = (parseInt(i.value || '0', 10) || 0) * Number(i.dataset.menh);
    tong += sub;
    $(`[data-sub="${i.dataset.menh}"]`).textContent = fmt(sub);
  });
  $('#cash-total').textContent = fmt(tong);
  if (!lastCashSummary) return;
  const s = { ...lastCashSummary, doanh_thu: num($('#cash-revenue').value), tong_dem: tong };
  s.tien_mat_nop = s.doanh_thu - s.mastercard - s.ck_thuong - s.ck_sau24h - s.ck_coc - s.ck_vat;
  s.chenh_lech = s.tong_dem - s.tien_mat_nop;
  renderCashSummary(s);
}

async function loadCash() {
  const ngay = $('#cash-date').value;
  const d = await api(`/api/cash/${ngay}`);
  $$('.qty').forEach((i) => { const q = d.counts[i.dataset.menh]; i.value = q ? q : ''; });
  $('#cash-revenue').value = d.doanh_thu ? fmt(d.doanh_thu) : '';
  $('#cash-note').value = d.ghi_chu || '';
  lastCashSummary = d.summary;
  previewCash();
  $('#adv-ngay').value = ngay;
  await loadAdvances();
}

async function saveCash() {
  const st = $('#cash-status');
  try {
    const d = await api(`/api/cash/${$('#cash-date').value}`, {
      method: 'PUT',
      body: {
        counts: countsFromInputs(),
        doanh_thu: num($('#cash-revenue').value),
        ghi_chu: $('#cash-note').value,
      },
    });
    lastCashSummary = d.summary;
    previewCash();
    setStatus(st, 'Đã lưu ngày ' + fmtDate($('#cash-date').value));
  } catch (e) {
    setStatus(st, e.message, false);
  }
}

async function loadAdvances() {
  const ngay = $('#cash-date').value;
  const d = await api(`/api/advances?from=${monthStart(ngay)}&to=${ngay}`);
  $('#adv-table tbody').innerHTML = d.items.map((a) => `
    <tr>
      <td>${fmtDate(a.ngay)}</td>
      <td>${esc(a.noi_dung)}</td>
      <td class="num">${a.so_luong ?? ''}</td>
      <td class="num">${fmt(a.so_tien)}</td>
      <td>${esc(a.nguoi || '')}</td>
      <td class="actions"><button class="link danger" data-del-adv="${a.id}">Xóa</button></td>
    </tr>`).join('') || '<tr><td colspan="6" class="empty">Chưa có ứng tiền trong tháng</td></tr>';
  $('#adv-total').textContent = 'Tổng ứng tiền từ đầu tháng đến ngày này: ' + fmt(d.tong);
}

async function addAdvance(ev) {
  ev.preventDefault();
  const st = $('#adv-status');
  try {
    await api('/api/advances', {
      method: 'POST',
      body: {
        ngay: $('#adv-ngay').value,
        noi_dung: $('#adv-noi').value,
        so_luong: $('#adv-sl').value ? Number($('#adv-sl').value) : null,
        so_tien: num($('#adv-tien').value),
        nguoi: $('#adv-nguoi').value,
      },
    });
    $('#adv-noi').value = ''; $('#adv-sl').value = ''; $('#adv-tien').value = ''; $('#adv-nguoi').value = '';
    setStatus(st, 'Đã thêm');
    await loadAdvances();
  } catch (e) {
    setStatus(st, e.message, false);
  }
}

// ---------- Chuyển khoản ----------
function resetTransferForm() {
  $('#tr-id').value = '';
  $('#tr-form-title').textContent = 'Thêm giao dịch';
  $('#tr-ngay').value = $('#cash-date').value || META.today;
  $('#tr-so-tien').value = '';
  $('#tr-bill-so').value = '';
  $('#tr-noi-dung').value = '';
  $('#tr-nhan-vien').value = '';
  $('#tr-da-chuyen').checked = false;
  $('#tr-ghi-chu').value = '';
  $('#tr-status').textContent = '';
}

async function loadTransfers() {
  const p = new URLSearchParams({ from: $('#tr-from').value, to: $('#tr-to').value });
  const nv = $('#tr-nv').value.trim();
  if (nv) p.set('nhan_vien', nv);
  const d = await api('/api/transfers?' + p.toString());
  TRANSFERS = d.items;
  $('#tr-table tbody').innerHTML = d.items.map((t) => `
    <tr>
      <td>${fmtDate(t.ngay)}</td>
      <td class="num">${fmt(t.so_tien)}</td>
      <td>${t.bill_so ?? ''}</td>
      <td>${esc(t.noi_dung || '')}</td>
      <td class="center">${t.da_chuyen ? '✔' : ''}</td>
      <td>${esc(t.nhan_vien || '')}<div class="sub">${esc(t.loai_label)}</div></td>
      <td>${esc(t.ghi_chu || '')}</td>
      <td class="actions">
        <button class="link" data-edit="${t.id}">Sửa</button>
        <button class="link danger" data-del="${t.id}">Xóa</button>
      </td>
    </tr>`).join('') || '<tr><td colspan="8" class="empty">Không có giao dịch</td></tr>';
  $('#tr-total').textContent = `${fmt(d.so_luong)} giao dịch · Tổng: ${fmt(d.tong)}`;
}

function editTransfer(id) {
  const t = TRANSFERS.find((x) => String(x.id) === String(id));
  if (!t) return;
  $('#tr-id').value = t.id;
  $('#tr-form-title').textContent = `Sửa giao dịch #${t.id}`;
  $('#tr-ngay').value = t.ngay;
  $('#tr-so-tien').value = fmt(t.so_tien);
  $('#tr-bill-so').value = t.bill_so ?? '';
  $('#tr-noi-dung').value = t.noi_dung || '';
  $('#tr-nhan-vien').value = t.nhan_vien || '';
  $('#tr-da-chuyen').checked = !!t.da_chuyen;
  $('#tr-ghi-chu').value = t.ghi_chu || '';
  $('#tr-status').textContent = '';
}

async function saveTransfer(ev) {
  ev.preventDefault();
  const id = $('#tr-id').value;
  const st = $('#tr-status');
  const payload = {
    ngay: $('#tr-ngay').value,
    so_tien: num($('#tr-so-tien').value),
    bill_so: $('#tr-bill-so').value ? Number($('#tr-bill-so').value) : null,
    noi_dung: $('#tr-noi-dung').value,
    da_chuyen: $('#tr-da-chuyen').checked,
    nhan_vien: $('#tr-nhan-vien').value,
    ghi_chu: $('#tr-ghi-chu').value,
  };
  try {
    if (id) await api(`/api/transfers/${id}`, { method: 'PUT', body: payload });
    else await api('/api/transfers', { method: 'POST', body: payload });
    setStatus(st, 'Đã lưu');
    await loadTransfers();
    await loadStaffList();
    resetTransferForm();
    setStatus(st, 'Đã lưu');
  } catch (e) {
    setStatus(st, e.message, false);
  }
}

async function deleteTransfer(id) {
  if (!confirm('Xóa giao dịch này?')) return;
  await api(`/api/transfers/${id}`, { method: 'DELETE' });
  await loadTransfers();
}

// ---------- MasterCard ----------
async function loadMastercard() {
  const p = new URLSearchParams({ from: $('#mc-from').value, to: $('#mc-to').value });
  const d = await api('/api/mastercard?' + p.toString());
  MASTERCARD = d.items;
  $('#mc-table tbody').innerHTML = d.items.map((m) => `
    <tr>
      <td>${fmtDate(m.ngay)}</td>
      <td class="num">${fmt(m.tong)}</td>
      <td class="num">${fmt(m.may_a)}</td>
      <td class="num">${fmt(m.may_g)}</td>
      <td class="num">${fmt(m.phi_phuc_vu)}</td>
      <td>${esc(m.ghi_chu || '')}</td>
      <td class="actions"><button class="link" data-mc="${m.ngay}">Sửa</button></td>
    </tr>`).join('') || '<tr><td colspan="7" class="empty">Không có dữ liệu</td></tr>';
  const t = d.tong;
  $('#mc-total').textContent = `Tổng: ${fmt(t.tong)} · Phí PV: ${fmt(t.phi_phuc_vu)}`;
}

function editMastercard(ngay) {
  const m = MASTERCARD.find((x) => x.ngay === ngay) || { ngay, tong: 0, may_a: 0, may_g: 0, phi_phuc_vu: 0, ghi_chu: '' };
  $('#mc-ngay').value = m.ngay;
  $('#mc-tong').value = m.tong ? fmt(m.tong) : '';
  $('#mc-may-a').value = m.may_a ? fmt(m.may_a) : '';
  $('#mc-may-g').value = m.may_g ? fmt(m.may_g) : '';
  $('#mc-phi').value = m.phi_phuc_vu ? fmt(m.phi_phuc_vu) : '';
  $('#mc-ghi-chu').value = m.ghi_chu || '';
  $('#mc-status').textContent = '';
}

async function saveMastercard(ev) {
  ev.preventDefault();
  const st = $('#mc-status');
  const ngay = $('#mc-ngay').value;
  try {
    const d = await api(`/api/mastercard/${ngay}`, {
      method: 'PUT',
      body: {
        tong: num($('#mc-tong').value),
        may_a: num($('#mc-may-a').value),
        may_g: num($('#mc-may-g').value),
        phi_phuc_vu: num($('#mc-phi').value),
        ghi_chu: $('#mc-ghi-chu').value,
      },
    });
    setStatus(st, d.warning ? 'Đã lưu. Cảnh báo: ' + d.warning : 'Đã lưu', !d.warning);
    await loadMastercard();
  } catch (e) {
    setStatus(st, e.message, false);
  }
}

async function deleteMastercard() {
  const ngay = $('#mc-ngay').value;
  if (!ngay || !confirm(`Xóa dữ liệu MasterCard ngày ${fmtDate(ngay)}?`)) return;
  await api(`/api/mastercard/${ngay}`, { method: 'DELETE' });
  await loadMastercard();
}

// ---------- Báo cáo ----------
// ---------- Tổng quan ----------
function kvRows(d, extra) {
  const row = (label, v, cls = '') => `<tr><th>${label}</th><td class="${cls}">${fmt(v)}</td></tr>`;
  return [
    row('Doanh thu', d.doanh_thu),
    row('MasterCard', d.mastercard),
    row('Chuyển khoản thường', d.ck_thuong),
    row('CK ca khuya sau 24h', d.ck_sau24h),
    row('Khách cọc công ty', d.ck_coc),
    row('CK VAT công ty', d.ck_vat),
    `<tr class="strong"><th>Tiền mặt phải nộp về</th><td>${fmt(d.tien_mat_nop)}</td></tr>`,
    row('Tổng tiền đã đếm', d.tong_dem),
    extra.dem,
    row('Phí phục vụ (MasterCard)', d.phi_phuc_vu),
    ...extra.rows,
  ].join('');
}

async function loadDashboard() {
  const d = await api('/api/dashboard?ngay=' + encodeURIComponent($('#db-date').value));
  const h = d.hom_nay;
  $('#db-range').textContent = `Lũy kế từ ${fmtDate(d.tu_ngay)} đến ${fmtDate(d.ngay)}`;
  $('#db-today-title').textContent = d.ngay === META.today ? 'Hôm nay' : `Ngày ${fmtDate(d.ngay)}`;
  $('#db-today').innerHTML = kvRows(h, {
    dem: `<tr class="strong"><th>Dư (+) / Thiếu (−)</th><td class="${h.da_dem ? signCls(h.chenh_lech) : 'muted'}">`
      + `${h.da_dem ? fmt(h.chenh_lech) : 'chưa đếm'}</td></tr>`,
    rows: [`<tr><th>Số giao dịch chuyển khoản</th><td>${fmt(d.giao_dich.hom_nay)}</td></tr>`],
  });
  const m = d.thang;
  $('#db-month').innerHTML = kvRows(m, {
    dem: `<tr class="strong"><th>Dư (+) / Thiếu (−) các ngày đã đếm</th><td class="${signCls(m.chenh_lech)}">`
      + `${fmt(m.chenh_lech)}</td></tr>`,
    rows: [
      `<tr><th>Số giao dịch chuyển khoản</th><td>${fmt(d.giao_dich.thang)}</td></tr>`,
      `<tr><th>Ứng tiền quầy</th><td>${fmt(d.ung_tien_thang)}</td></tr>`,
      `<tr><th>Số ngày có dữ liệu / đã đếm tiền</th><td>${fmt(d.so_ngay)} / ${fmt(d.so_ngay_da_dem)}</td></tr>`,
    ],
  });
  const alerts = [
    ...d.ngay_lech.map((x) => `<li><a href="#" data-day="${x.ngay}">${fmtDate(x.ngay)}</a>: `
      + `<span class="${signCls(x.chenh_lech)}">${x.chenh_lech > 0 ? 'dư' : 'thiếu'} ${fmt(Math.abs(x.chenh_lech))}</span></li>`),
    ...d.ngay_chua_dem.map((n) => `<li><a href="#" data-day="${n}">${fmtDate(n)}</a>: có doanh thu nhưng chưa đếm tiền</li>`),
  ];
  // Dữ liệu nhập từ Excel chỉ có số tờ của một ngày: danh sách có thể dài, chỉ hiện vài ngày đầu
  const SHOW = 8;
  if (alerts.length > SHOW) alerts.splice(SHOW, alerts.length - SHOW, `<li class="muted">… và ${alerts.length - SHOW} ngày khác</li>`);
  $('#db-alerts').innerHTML = alerts.length ? `<ul class="alerts">${alerts.join('')}</ul>`
    : '<p class="status ok">Không có ngày nào lệch hoặc chưa đếm tiền.</p>';
  $('#db-staff tbody').innerHTML = d.top_nhan_vien.map((s) => `
    <tr><td>${esc(s.ma)}</td><td>${esc(s.ho_ten)}</td>
      <td class="num">${fmt(s.so_giao_dich)}</td><td class="num">${fmt(s.tong)}</td></tr>`).join('')
    || '<tr><td colspan="4" class="empty">Chưa có giao dịch</td></tr>';
}

// ---------- Sao lưu / khôi phục ----------
const BACKUP_REASON = {
  thu_cong: 'Sao lưu thủ công',
  truoc_nhap_excel: 'Trước khi nhập Excel',
  truoc_khoi_phuc: 'Trước khi khôi phục',
  truoc_nang_cap: 'Trước khi nâng cấp',
};
const fmtTime = (iso) => (iso ? `${fmtDate(iso.slice(0, 10))} ${iso.slice(11, 16)}` : '');
const fmtSize = (n) => (n >= 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`);

async function loadBackups() {
  const d = await api('/api/backups');
  $('#bk-dir').textContent = d.dir;
  $('#bk-table tbody').innerHTML = d.items.map((b) => {
    const ok = b.has_metadata;
    return `<tr>
      <td>${ok ? fmtTime(b.created) : '<span class="muted">không rõ</span>'}<div class="sub">${esc(b.name)}</div></td>
      <td>${ok ? esc(BACKUP_REASON[b.reason] || b.reason) : ''}</td>
      <td class="num">${ok ? fmt(b.counts.transfers) : ''}</td>
      <td class="num">${ok ? fmt(b.totals['transfers.so_tien']) : ''}</td>
      <td class="num">${fmtSize(b.size)}</td>
      <td>${ok ? '<span class="pos">Đủ file</span>' : '<span class="neg">Thiếu hoặc hỏng file .json</span>'}</td>
      <td class="actions">${ok ? `<button class="link danger" data-restore="${esc(b.name)}">Khôi phục</button>` : ''}</td>
    </tr>`;
  }).join('') || '<tr><td colspan="7" class="empty">Chưa có bản sao lưu nào</td></tr>';
}

function setBackupBusy(busy) {
  $$('#tab-backup button').forEach((b) => { b.disabled = busy; });
}

async function createBackup() {
  const st = $('#bk-status');
  setBackupBusy(true);
  setStatus(st, 'Đang sao lưu...');
  try {
    const b = await api('/api/backups', { method: 'POST', body: {} });
    setStatus(st, `Đã sao lưu: ${b.name}`);
    await loadBackups();
  } catch (e) {
    setStatus(st, e.message, false);
  } finally {
    setBackupBusy(false);
  }
}

async function restoreBackup(name) {
  const st = $('#bk-status');
  let sent = false;  // đã gửi lệnh khôi phục thật (confirm: true)
  setBackupBusy(true);
  setStatus(st, 'Đang kiểm tra file sao lưu...');
  try {
    // Bước 1: chỉ kiểm tra file (không đổi gì)
    const check = await apiRaw('/api/backups/restore', { name });
    if (!check.data.backup) { setStatus(st, check.data.error, false); return; }
    const b = check.data.backup;
    const msg = `KHÔI PHỤC bản sao lưu lúc ${fmtTime(b.created)} (${BACKUP_REASON[b.reason] || b.reason})?\n\n`
      + `Bản này có ${fmt(b.counts.transfers)} giao dịch chuyển khoản, tổng ${fmt(b.totals['transfers.so_tien'])}.\n\n`
      + 'Toàn bộ dữ liệu hiện tại sẽ bị THAY bằng bản này. Phần mềm sẽ sao lưu dữ liệu hiện tại trước.';
    if (!confirm(msg)) { setStatus(st, 'Đã hủy, không thay đổi gì.'); return; }
    // Bước 2: khôi phục thật
    setStatus(st, 'Đang sao lưu dữ liệu hiện tại và khôi phục, vui lòng chờ...');
    sent = true;
    const r = await apiRaw('/api/backups/restore', { name, confirm: true });
    const d = r.data;
    if (r.status === 200) {
      const text = `ĐÃ KHÔI PHỤC ${d.restored}. Bản sao lưu trước khi khôi phục: ${d.safety_backup}.`
        + (d.content_verified ? ' Số dòng và tổng tiền khớp với file sao lưu.' : '');
      setStatus(st, text);
      alert(text);
    } else if (d.outcome === 'rolled_back') {
      setStatus(st, d.error, false);
      alert('Khôi phục KHÔNG thành công. Dữ liệu vẫn như trước.\n\n' + d.error);
    } else if (d.outcome === 'unknown') {
      setStatus(st, d.error, false);
      alert('CẦN KIỂM TRA: không xác định được kết quả khôi phục.\n\n' + d.error);
    } else if (!r.parsed) {
      setStatus(st, NO_RESULT, false);
      alert('CẦN KIỂM TRA: ' + NO_RESULT);
    } else {
      setStatus(st, d.error, false);
    }
  } catch (e) {
    if (!sent) { setStatus(st, e.message, false); return; }
    // Lỗi mạng sau khi đã gửi lệnh khôi phục: không biết máy chủ đã làm tới đâu
    setStatus(st, NO_RESULT, false);
    alert('CẦN KIỂM TRA: ' + NO_RESULT + '\n\n(' + e.message + ')');
  } finally {
    setBackupBusy(false);
    // Đã gửi lệnh: dữ liệu (và có thể cả phiên bản cấu trúc) có thể đã đổi -> kiểm tra lại từ đầu,
    // tải lại tab đang mở hoặc hiện trang hướng dẫn
    if (sent) await refreshAfterChange();
  }
}

// Sau thao tác có thể đã đổi dữ liệu: kiểm tra lại; máy chủ không trả lời thì hiện trang hướng dẫn
async function refreshAfterChange() {
  try {
    await openApp();
  } catch (e) {
    showSetup({ message: 'Không kết nối được phần mềm để kiểm tra lại dữ liệu: ' + e.message
      + '. Bấm "Thử lại"; nếu vẫn lỗi, đóng và mở lại phần mềm.' });
  }
}

async function loadReport() {
  const p = new URLSearchParams({ from: $('#rp-from').value, to: $('#rp-to').value });
  const d = await api('/api/report?' + p.toString());
  $('#rp-days tbody').innerHTML = d.days.map((r) => `
    <tr>
      <td>${fmtDate(r.ngay)}</td>
      <td class="num">${fmt(r.doanh_thu)}</td>
      <td class="num">${fmt(r.mastercard)}</td>
      <td class="num">${fmt(r.ck_thuong)}</td>
      <td class="num">${fmt(r.ck_sau24h)}</td>
      <td class="num">${fmt(r.ck_coc)}</td>
      <td class="num">${fmt(r.ck_vat)}</td>
      <td class="num">${fmt(r.tien_mat_nop)}</td>
      <td class="num">${fmt(r.tong_dem)}</td>
      <td class="num ${r.da_dem ? signCls(r.chenh_lech) : 'muted'}">${r.da_dem ? fmt(r.chenh_lech) : 'chưa đếm'}</td>
      <td class="num">${fmt(r.phi_phuc_vu)}</td>
    </tr>`).join('') || '<tr><td colspan="11" class="empty">Không có dữ liệu trong khoảng này</td></tr>';
  const t = d.totals;
  $('#rp-days tfoot').innerHTML = `
    <tr>
      <th>TỔNG</th>
      <td class="num">${fmt(t.doanh_thu)}</td><td class="num">${fmt(t.mastercard)}</td>
      <td class="num">${fmt(t.ck_thuong)}</td><td class="num">${fmt(t.ck_sau24h)}</td>
      <td class="num">${fmt(t.ck_coc)}</td><td class="num">${fmt(t.ck_vat)}</td>
      <td class="num">${fmt(t.tien_mat_nop)}</td><td class="num">${fmt(t.tong_dem)}</td>
      <td class="num ${signCls(t.chenh_lech)}">${fmt(t.chenh_lech)}</td>
      <td class="num">${fmt(t.phi_phuc_vu)}</td>
    </tr>`;
  $('#rp-staff tbody').innerHTML = d.staff.map((s) => `
    <tr>
      <td>${esc(s.ma)}</td><td>${esc(s.ho_ten)}</td><td>${esc(s.loai_label)}</td>
      <td class="num">${fmt(s.so_giao_dich)}</td><td class="num">${fmt(s.tong)}</td>
    </tr>`).join('') || '<tr><td colspan="5" class="empty">Không có dữ liệu</td></tr>';
  const totalStaff = d.staff.reduce((a, s) => a + s.tong, 0);
  const totalGd = d.staff.reduce((a, s) => a + s.so_giao_dich, 0);
  $('#rp-staff tfoot').innerHTML = `<tr><th colspan="3">TỔNG</th><td class="num">${fmt(totalGd)}</td><td class="num">${fmt(totalStaff)}</td></tr>`;
}

function exportReport() {
  const p = new URLSearchParams({ from: $('#rp-from').value, to: $('#rp-to').value });
  window.location.href = '/api/export?' + p.toString();
}

// ---------- Nhân viên ----------
async function loadStaffList() {
  const list = await api('/api/staff');
  $('#staff-list').innerHTML = list.map((s) => `<option value="${esc(s.ma)}">${esc(s.ho_ten)}</option>`).join('');
  return list;
}

async function loadStaff() {
  const list = await loadStaffList();
  $('#st-table tbody').innerHTML = list.map((s) => `
    <tr>
      <td>${esc(s.ma)}</td>
      <td>${esc(s.ho_ten || '')}</td>
      <td>${esc(s.loai_label)}</td>
      <td class="actions">
        <button class="link" data-st-edit="${esc(s.ma_key)}">Sửa</button>
        <button class="link danger" data-st-del="${esc(s.ma_key)}">Xóa</button>
      </td>
    </tr>`).join('') || '<tr><td colspan="4" class="empty">Chưa có nhân viên</td></tr>';
  window.__staff = list;
}

function editStaff(key) {
  const s = (window.__staff || []).find((x) => x.ma_key === key);
  if (!s) return;
  $('#st-ma').value = s.ma;
  $('#st-ten').value = s.ho_ten || '';
  $('#st-loai').value = s.loai;
}

async function saveStaff(ev) {
  ev.preventDefault();
  const st = $('#st-status');
  try {
    await api('/api/staff', {
      method: 'PUT',
      body: { ma: $('#st-ma').value, ho_ten: $('#st-ten').value, loai: $('#st-loai').value },
    });
    setStatus(st, 'Đã lưu');
    await loadStaff();
  } catch (e) {
    setStatus(st, e.message, false);
  }
}

async function deleteStaff(key) {
  if (!confirm('Xóa khai báo nhân viên này? (Giao dịch cũ vẫn được giữ nguyên)')) return;
  await api('/api/staff/' + encodeURIComponent(key), { method: 'DELETE' });
  await loadStaff();
}

// ---------- Nhập Excel ----------
async function importExcel(ev) {
  ev.preventDefault();
  const st = $('#import-status');
  const file = $('#import-file').files[0];
  if (!file) return;
  if (!confirm('Dữ liệu chuyển khoản, MasterCard, điếm tiền và ứng tiền hiện có sẽ bị thay thế. Tiếp tục?')) return;
  setStatus(st, 'Đang nhập...');
  try {
    const fd = new FormData();
    fd.append('file', file);
    const d = await api('/api/import', { method: 'POST', body: fd });
    const s = d.stats;
    setStatus(st, `Xong: ${fmt(s.chuyen_khoan)} giao dịch CK, ${fmt(s.mastercard)} ngày MasterCard, `
      + `${fmt(s.ngay_doanh_thu)} ngày có doanh thu, ${fmt(s.ung_tien)} dòng ứng tiền, `
      + `${fmt(s.nhan_vien)} nhân viên mới.`
      + (s.bo_qua ? ` Bỏ qua ${s.bo_qua} dòng thiếu ngày.` : ''));
    await loadCash();
  } catch (e) {
    setStatus(st, e.message, false);
  }
}

// ---------- Khởi tạo ----------
function bindEvents() {
  $('#db-date').addEventListener('change', () => loadDashboard().catch((e) => alert(e.message)));
  $('#db-alerts').addEventListener('click', (e) => {
    const day = e.target.dataset.day;
    if (!day) return;
    e.preventDefault();
    $('#cash-date').value = day;
    showTab('cash');
  });
  $('#bk-create').addEventListener('click', createBackup);
  $('#bk-refresh').addEventListener('click', () => loadBackups().catch((e) => alert(e.message)));
  $('#bk-table tbody').addEventListener('click', (e) => {
    if (e.target.dataset.restore) restoreBackup(e.target.dataset.restore);
  });
  $('#cash-date').addEventListener('change', () => loadCash().catch((e) => alert(e.message)));
  $('#cash-save').addEventListener('click', saveCash);
  $('#adv-form').addEventListener('submit', addAdvance);
  $('#adv-table tbody').addEventListener('click', async (e) => {
    const id = e.target.dataset.delAdv;
    if (!id || !confirm('Xóa dòng ứng tiền này?')) return;
    await api(`/api/advances/${id}`, { method: 'DELETE' });
    await loadAdvances();
  });

  $('#tr-filter').addEventListener('click', () => loadTransfers().catch((e) => alert(e.message)));
  $('#tr-form').addEventListener('submit', saveTransfer);
  $('#tr-reset').addEventListener('click', resetTransferForm);
  $('#tr-table tbody').addEventListener('click', (e) => {
    if (e.target.dataset.edit) editTransfer(e.target.dataset.edit);
    if (e.target.dataset.del) deleteTransfer(e.target.dataset.del).catch((er) => alert(er.message));
  });

  $('#mc-filter').addEventListener('click', () => loadMastercard().catch((e) => alert(e.message)));
  $('#mc-form').addEventListener('submit', saveMastercard);
  $('#mc-delete').addEventListener('click', () => deleteMastercard().catch((e) => alert(e.message)));
  $('#mc-table tbody').addEventListener('click', (e) => {
    if (e.target.dataset.mc) editMastercard(e.target.dataset.mc);
  });

  $('#rp-view').addEventListener('click', () => loadReport().catch((e) => alert(e.message)));
  $('#rp-export').addEventListener('click', exportReport);

  $('#st-form').addEventListener('submit', saveStaff);
  $('#st-table tbody').addEventListener('click', (e) => {
    if (e.target.dataset.stEdit) editStaff(e.target.dataset.stEdit);
    if (e.target.dataset.stDel) deleteStaff(e.target.dataset.stDel).catch((er) => alert(er.message));
  });

  $('#import-form').addEventListener('submit', importExcel);
}

// ---------- Database chưa sẵn sàng: trang hướng dẫn ----------
function showSetup(st) {
  document.body.classList.add('not-ready');
  $('#setup').hidden = false;
  $('#setup-message').textContent = st.message || 'Không kết nối được database.';
  $('#setup-detail').textContent = st.detail || '';
  $('#setup-detail-box').hidden = !st.detail;
  $('#setup-upgrade').hidden = !st.can_upgrade;
  $('#setup-upgrade-btn').hidden = !st.can_upgrade;
}

function hideSetup() {
  document.body.classList.remove('not-ready');
  $('#setup').hidden = true;
}

// Trả true khi database sẵn sàng; nếu chưa thì hiện trang hướng dẫn
async function checkReady() {
  const st = await api('/api/status');
  if (st.ok) { hideSetup(); return true; }
  showSetup(st);
  return false;
}

function bindSetup() {
  const status = $('#setup-status');
  $('#setup-retry').addEventListener('click', async () => {
    setStatus(status, 'Đang kiểm tra...');
    try {
      if (await openApp()) setStatus(status, ''); else setStatus(status, 'Vẫn chưa được.', false);
    } catch (e) { setStatus(status, e.message, false); }
  });
  $('#setup-upgrade-btn').addEventListener('click', async () => {
    if (!confirm('Sao lưu toàn bộ dữ liệu rồi nâng cấp cấu trúc database lên phiên bản của phần mềm này?')) return;
    const btns = [$('#setup-retry'), $('#setup-upgrade-btn')];
    btns.forEach((b) => { b.disabled = true; });
    setStatus(status, 'Đang sao lưu và nâng cấp, vui lòng chờ...');
    let r;
    try {
      r = await apiRaw('/api/schema/upgrade', { confirm: true });
    } catch (e) {
      r = { status: 0, parsed: false, data: { error: e.message } };
    }
    btns.forEach((b) => { b.disabled = false; });
    const d = r.data;
    if (r.status === 200) {
      setStatus(status, `Đã nâng cấp. Bản sao lưu trước khi nâng cấp: ${d.backup}`);
      alert(`Đã nâng cấp cấu trúc database.\nBản sao lưu trước khi nâng cấp: ${d.backup}`);
    } else if (!r.parsed) {
      setStatus(status, NO_RESULT, false);
      alert('CẦN KIỂM TRA: ' + NO_RESULT);
    } else {
      setStatus(status, d.error, false);   // máy chủ đã nói rõ: không thay đổi / cần kiểm tra
      if (d.outcome === 'unknown') alert('CẦN KIỂM TRA: ' + d.error);
    }
    await refreshAfterChange();  // kiểm tra lại trạng thái (lời nhắn ở trên vẫn giữ trên trang hướng dẫn)
  });
}

// Kiểm tra database rồi mở giao diện chính; trả false nếu đang hiện trang hướng dẫn
async function openApp() {
  if (!(await checkReady())) return false;
  try {
    await start();
  } catch (e) {
    showSetup({ message: 'Không tải được dữ liệu: ' + e.message });
    return false;
  }
  return true;
}

// Dựng giao diện một lần (init), rồi tải dữ liệu; lỗi khi tải thì bấm "Thử lại" được
let initialized = false;
async function start() {
  if (!initialized) {
    await init();
    initialized = true;
  }
  await loadStaffList();
  await loadCash();
  const active = $('#tabs button.active');
  if (active && loaders[active.dataset.tab]) await loaders[active.dataset.tab]();
}

async function init() {
  META = await api('/api/meta');
  const t = META.today;

  buildCashTable();
  $('#st-loai').innerHTML = META.loai.map((l) => `<option value="${l.value}">${esc(l.label)}</option>`).join('');

  $('#db-date').value = t;
  $('#cash-date').value = t;
  $('#tr-from').value = monthStart(t);
  $('#tr-to').value = t;
  $('#mc-from').value = monthStart(t);
  $('#mc-to').value = t;
  $('#rp-from').value = monthStart(t);
  $('#rp-to').value = t;
  $('#mc-ngay').value = t;
  resetTransferForm();

  loaders.dashboard = loadDashboard;
  loaders.backup = loadBackups;
  loaders.cash = loadCash;
  loaders.transfers = async () => { await loadStaffList(); await loadTransfers(); };
  loaders.mastercard = loadMastercard;
  loaders.report = loadReport;
  loaders.staff = loadStaff;

  bindEvents();
}

bindSetup();
openApp().catch((e) => showSetup({ message: 'Không kết nối được máy chủ: ' + e.message }));
