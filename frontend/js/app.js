/* 互传前端。整套逻辑只依赖本机服务端的 HTTP 接口，
   桌面窗口和手机浏览器跑的是同一份代码。 */
'use strict';

const $ = (sel) => document.querySelector(sel);

const state = {
    info: null,
    peers: [],
    notes: [],
    files: [],
    peerId: null,
    editingNoteId: null,
    editingImages: [],
    saveRootRaw: '',
};

// 目录浏览弹窗的临时状态：choose = 选储存目录，browse = 只查看
const dirState = { mode: 'choose', path: '', parent: '', roots: [], fromSettings: false };

/* ---------------- 基础工具 ---------------- */

async function api(path, options = {}) {
    const { method = 'GET', body, headers } = options;
    const init = { method, headers: { ...(headers || {}) } };
    if (body !== undefined) {
        init.headers['Content-Type'] = 'application/json';
        init.body = JSON.stringify(body);
    }
    let res;
    try {
        res = await fetch(path, init);
    } catch (err) {
        throw new Error('连不上本机服务，应用可能刚启动');
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok || data.ok === false) {
        const err = new Error(data.error || `请求失败（${res.status}）`);
        err.status = res.status;
        throw err;
    }
    return data;
}

let toastTimer = null;
function toast(message, kind = '') {
    const el = $('#toast');
    el.textContent = message;
    el.className = 'toast' + (kind ? ' is-' + kind : '');
    el.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.hidden = true; }, kind === 'error' ? 4200 : 2400);
}

function formatSize(bytes) {
    if (!bytes) return '0 B';
    const units = ['B', 'KB', 'MB', 'GB'];
    let value = bytes;
    let i = 0;
    while (value >= 1024 && i < units.length - 1) { value /= 1024; i += 1; }
    return (value >= 10 || i === 0 ? Math.round(value) : value.toFixed(1)) + ' ' + units[i];
}

function formatTime(iso) {
    if (!iso) return '';
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return iso;
    const pad = (n) => String(n).padStart(2, '0');
    const sameDay = date.toDateString() === new Date().toDateString();
    const time = `${pad(date.getHours())}:${pad(date.getMinutes())}`;
    return sameDay ? time : `${date.getMonth() + 1}/${date.getDate()} ${time}`;
}

function escapeHtml(text) {
    return String(text == null ? '' : text)
        .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

/* ---------------- 配对码 ---------------- */

function codeKey(deviceId) { return 'peer-code:' + deviceId; }
function getPeerCode(deviceId) { return localStorage.getItem(codeKey(deviceId)) || ''; }

let codeResolver = null;

function askCode(peer) {
    $('#code-target').textContent = `「${peer.name}」设置了配对码，输入一次后本机会记住。`;
    $('#code-input').value = '';
    $('#modal-code').hidden = false;
    $('#code-input').focus();
    return new Promise((resolve) => { codeResolver = resolve; });
}

function closeCodeModal(value) {
    $('#modal-code').hidden = true;
    const resolve = codeResolver;
    codeResolver = null;
    if (resolve) resolve(value);
}

/* ---------------- 设备 ---------------- */

function currentPeer() {
    return state.peers.find((p) => p.id === state.peerId) || null;
}

function requirePeer() {
    const peer = currentPeer();
    if (!peer) throw new Error('先在左边选一台设备');
    return peer;
}

function renderPeers() {
    const list = $('#peer-list');
    $('#peer-count').textContent = String(state.peers.length);
    if (state.peers.length === 0) {
        list.innerHTML = '';
        $('#peer-hint').textContent = '没找到设备。确认两台机器连的是同一个 WiFi，然后点右上角「重新扫描」。';
        return;
    }
    $('#peer-hint').textContent = '点一下设备选中它，之后发的笔记和文件都会送到这台机器。';
    list.innerHTML = state.peers.map((peer) => `
        <li data-id="${escapeHtml(peer.id)}" class="${peer.id === state.peerId ? 'is-active' : ''}">
            <span class="dot"></span>
            <span class="who">
                <b>${escapeHtml(peer.name)}</b>
                <em>${escapeHtml(peer.platform)} · ${escapeHtml(peer.host)}${peer.port ? ':' + peer.port : ''}</em>
            </span>
        </li>
    `).join('');
}

async function scanPeers() {
    const btn = $('#btn-rescan');
    btn.disabled = true;
    btn.textContent = '扫描中…';
    try {
        const data = await api('/api/devices');
        const found = data.devices || [];
        // 手动添加过的设备不因一次扫描没应答就丢掉
        const manual = state.peers.filter((p) => p.manual);
        state.peers = found.concat(manual);
        if (!state.peers.some((p) => p.id === state.peerId)) state.peerId = null;
        renderPeers();
    } catch (err) {
        toast(err.message, 'error');
    } finally {
        btn.disabled = false;
        btn.textContent = '重新扫描';
    }
}

async function addPeerManually() {
    const input = $('#manual-addr');
    let raw = input.value.trim();
    if (!raw) return;
    raw = raw.replace(/^https?:\/\//, '').replace(/\/.*$/, '');
    const [host, portText] = raw.split(':');
    // 不写端口时用本机服务实际端口，而不是写死旧端口 8787
    const defaultPort = (state.info && state.info.port) || 18887;
    const port = Number(portText) || defaultPort;
    if (!host) {
        toast(`地址格式不对，应该像 192.168.1.9:${defaultPort}`, 'error');
        return;
    }
    const id = `manual:${host}:${port}`;
    if (state.peers.some((p) => p.id === id)) {
        toast('这个地址已经在列表里了');
        return;
    }
    // 先问一下对面是谁，顺便验证地址通不通
    let name = host;
    let platform = '手动添加';
    try {
        const res = await fetch(`http://${host}:${port}/api/info`);
        const info = await res.json();
        name = info.name || host;
        platform = info.platform || platform;
    } catch (err) {
        toast('连不上这个地址，仍然加入列表，可用性请自行确认', 'error');
    }
    state.peers.push({ id, name, platform, host, port, manual: true });
    state.peerId = id;
    input.value = '';
    renderPeers();
    toast(`已加入「${name}」`, 'ok');
}

/* ---------------- 发送 ---------------- */

async function send(payload, noteLabel) {
    const peer = requirePeer();
    const body = { target: `${peer.host}:${peer.port}`, ...payload, code: getPeerCode(peer.id) };
    try {
        await api('/api/send', { method: 'POST', body });
    } catch (err) {
        if (err.status === 502 && err.message.includes('配对码')) {
            const code = await askCode(peer);
            if (code === null) return false;
            localStorage.setItem(codeKey(peer.id), code);
            return send(payload, noteLabel);
        }
        throw err;
    }
    toast(`${noteLabel}已发送到「${peer.name}」`, 'ok');
    return true;
}

/* ---------------- 笔记 ---------------- */

function renderNotes() {
    const list = $('#note-list');
    if (state.notes.length === 0) {
        list.innerHTML = '<li class="empty">还没有笔记。上面写一条，保存后就能发到别的设备。</li>';
        return;
    }
    list.innerHTML = state.notes.map((note) => {
        const title = note.title || note.content.split('\n')[0].slice(0, 40) || '无标题';
        return `
        <li class="item" data-id="${escapeHtml(note.id)}">
            <div class="item-main" data-open="${escapeHtml(note.id)}">
                <p class="item-title">${escapeHtml(title)}</p>
                ${note.title ? `<p class="item-body">${escapeHtml(note.content.slice(0, 200))}</p>` : ''}
                ${(note.images || []).length ? `<div class="thumb-row">${note.images.map((fid) => `
                    <img class="thumb-view" src="${imageUrl(fid)}" alt="" loading="lazy">`).join('')}</div>` : ''}
                <div class="item-meta">
                    <span>${escapeHtml(formatTime(note.updated_at))}</span>
                    ${note.peer ? `<span>来自 ${escapeHtml(note.peer)}</span>` : ''}
                </div>
            </div>
            <div class="item-actions">
                <button class="btn btn-sm" data-act="send">发送</button>
                <button class="btn btn-sm" data-act="edit">编辑</button>
                <button class="btn btn-sm btn-danger" data-act="delete">删除</button>
            </div>
        </li>`;
    }).join('');
}

async function loadNotes() {
    const data = await api('/api/notes');
    state.notes = data.notes || [];
    renderNotes();
}

function openNoteView(noteId) {
    const note = state.notes.find((n) => n.id === noteId);
    if (!note) return;
    const title = note.title || note.content.split('\n')[0].slice(0, 40) || '无标题';
    $('#note-view-title').textContent = title;
    $('#note-view-meta').textContent = [
        formatTime(note.updated_at),
        note.peer ? `来自 ${note.peer}` : '',
        note.content ? `${note.content.length} 字` : '',
    ].filter(Boolean).join(' · ');
    $('#note-view-body').textContent = note.content || '（没有正文）';

    const images = note.images || [];
    const box = $('#note-view-images');
    box.hidden = images.length === 0;
    box.innerHTML = images.map((fid) => `
        <img class="thumb-view" src="${imageUrl(fid)}" alt="" loading="lazy">`).join('');

    $('#btn-note-view-send').dataset.id = noteId;
    $('#btn-note-view-edit').dataset.id = noteId;
    $('#modal-note').hidden = false;
}

function closeNoteView() {
    $('#modal-note').hidden = true;
}

function resetEditor() {
    state.editingNoteId = null;
    state.editingImages = [];
    $('#note-title').value = '';
    $('#note-content').value = '';
    $('#note-editing').textContent = '';
    $('#btn-note-cancel').hidden = true;
    $('#btn-note-save').textContent = '保存到本机';
    renderEditorImages();
}

function imageUrl(fileId) {
    return '/api/files/' + encodeURIComponent(fileId) + '/download';
}

function renderEditorImages() {
    const box = $('#note-images');
    if (state.editingImages.length === 0) {
        box.hidden = true;
        box.innerHTML = '';
        return;
    }
    box.hidden = false;
    box.innerHTML = state.editingImages.map((img) => `
        <span class="thumb">
            <img class="thumb-view" src="${imageUrl(img.id)}" alt="">
            <button type="button" class="thumb-edit" data-id="${escapeHtml(img.id)}" title="编辑图片">&#9998;</button>
            <button type="button" class="thumb-del" data-id="${escapeHtml(img.id)}" title="移除">&times;</button>
        </span>`).join('');
}

/* ---------------- 图片编辑（旋转 / 翻转） ---------------- */

const imgEdit = { itemId: null, name: '', img: null, rot: 0, flipH: false, flipV: false };

function openImageEditor(item) {
    const img = new Image();
    img.onload = () => {
        imgEdit.itemId = item.id;
        imgEdit.name = item.name || 'image';
        imgEdit.img = img;
        imgEdit.rot = 0;
        imgEdit.flipH = false;
        imgEdit.flipV = false;
        drawImageEdit();
        $('#modal-imgedit').hidden = false;
    };
    img.onerror = () => toast('图片加载失败', 'error');
    img.src = imageUrl(item.id);
}

function drawImageEdit() {
    const img = imgEdit.img;
    if (!img) return;
    const canvas = $('#imgedit-canvas');
    const quarter = imgEdit.rot % 180 !== 0;
    const w = img.naturalWidth;
    const h = img.naturalHeight;
    canvas.width = quarter ? h : w;
    canvas.height = quarter ? w : h;
    const ctx = canvas.getContext('2d');
    ctx.save();
    ctx.translate(canvas.width / 2, canvas.height / 2);
    ctx.rotate((imgEdit.rot * Math.PI) / 180);
    ctx.scale(imgEdit.flipH ? -1 : 1, imgEdit.flipV ? -1 : 1);
    ctx.drawImage(img, -w / 2, -h / 2);
    ctx.restore();
}

async function saveImageEdit() {
    if (!imgEdit.img) return;
    const btn = $('#imgedit-save');
    btn.disabled = true;
    try {
        const canvas = $('#imgedit-canvas');
        const blob = await new Promise((resolve) => canvas.toBlob(resolve, 'image/jpeg', 0.92));
        if (!blob) throw new Error('生成图片失败');
        const base = (imgEdit.name || 'image').replace(/\.[^.]+$/, '') || 'image';
        const file = new File([blob], `${base}.jpg`, { type: 'image/jpeg' });
        const record = await uploadOne(file);
        if (!record) throw new Error('保存失败');
        const oldId = imgEdit.itemId;
        state.editingImages = state.editingImages.map((img) => (
            img.id === oldId ? { id: record.id, name: record.name } : img
        ));
        $('#modal-imgedit').hidden = true;
        renderEditorImages();
        toast('图片已更新', 'ok');
        loadFiles().catch(() => {});
    } catch (err) {
        toast(err.message, 'error');
    } finally {
        btn.disabled = false;
    }
}

async function addImages(fileList) {
    const images = Array.from(fileList || []).filter((f) => f.type.startsWith('image/'));
    if (images.length === 0) {
        if (fileList && fileList.length) toast('只支持图片', 'error');
        return;
    }
    for (const file of images) {
        try {
            const record = await uploadOne(file);
            if (record) state.editingImages.push({ id: record.id, name: record.name });
        } catch (err) {
            toast(`${file.name}：${err.message}`, 'error');
        }
    }
    renderEditorImages();
}

async function saveNote() {
    const title = $('#note-title').value.trim();
    const content = $('#note-content').value.trim();
    if (!title && !content) {
        toast('先写点内容', 'error');
        return;
    }
    const body = {
        title,
        content,
        images: state.editingImages.map((img) => img.id),
    };
    if (state.editingNoteId) body.id = state.editingNoteId;
    try {
        await api('/api/notes', { method: 'POST', body });
        resetEditor();
        await loadNotes();
        toast('已保存到本机', 'ok');
    } catch (err) {
        toast(err.message, 'error');
    }
}

async function onNoteAction(id, act) {
    const note = state.notes.find((n) => n.id === id);
    if (!note) return;
    if (act === 'send') {
        try {
            await send({ note_id: id }, '笔记');
        } catch (err) {
            toast(err.message, 'error');
        }
    } else if (act === 'edit') {
        state.editingNoteId = id;
        $('#note-title').value = note.title;
        $('#note-content').value = note.content;
        state.editingImages = (note.images || []).map((fid) => ({ id: fid, name: '' }));
        renderEditorImages();
        $('#note-editing').textContent = '正在编辑已有笔记';
        $('#btn-note-cancel').hidden = false;
        $('#btn-note-save').textContent = '保存修改';
        $('#note-content').focus();
    } else if (act === 'delete') {
        try {
            await api('/api/notes/' + encodeURIComponent(id), { method: 'DELETE' });
            await loadNotes();
            toast('已删除');
        } catch (err) {
            toast(err.message, 'error');
        }
    }
}

/* ---------------- 文件 ---------------- */

function fileItemHtml(file) {
    return `
        <li class="item" data-id="${escapeHtml(file.id)}">
            <div class="item-main">
                <p class="item-title">${escapeHtml(file.name)}</p>
                <div class="item-meta">
                    <span>${formatSize(file.size)}</span>
                    <span>${escapeHtml(formatTime(file.created_at))}</span>
                    ${file.peer ? `<span>${file.direction === 'out' ? '发往' : '来自'} ${escapeHtml(file.peer)}</span>` : ''}
                </div>
            </div>
            <div class="item-actions">
                <button class="btn btn-sm" data-act="open">打开</button>
                <button class="btn btn-sm" data-act="send">发送</button>
                <button class="btn btn-sm btn-ghost" data-act="locate">所在目录</button>
                <button class="btn btn-sm" data-act="download">下载</button>
                <button class="btn btn-sm btn-danger" data-act="delete">删除</button>
            </div>
        </li>`;
}

function renderFileGroup(list, files, emptyText) {
    if (files.length === 0) {
        list.innerHTML = `<li class="empty">${escapeHtml(emptyText)}</li>`;
        return;
    }
    list.innerHTML = files.map(fileItemHtml).join('');
}

function renderFiles() {
    // direction 缺省视为收到的（老记录没有区分方向时的默认语义）
    const incoming = state.files.filter((f) => (f.direction || 'in') !== 'out');
    const outgoing = state.files.filter((f) => f.direction === 'out');
    $('#count-in').textContent = String(incoming.length);
    $('#count-out').textContent = String(outgoing.length);
    renderFileGroup($('#file-list-in'), incoming, '还没有收到文件。别的设备发过来后会出现在这里。');
    renderFileGroup($('#file-list-out'), outgoing, '本机还没有文件。点上面「选择文件」或「加图片」。');
}

async function loadFiles() {
    const data = await api('/api/files');
    state.files = data.files || [];
    renderFiles();
}

function uploadOne(file) {
    return new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        // 本机选的文件一律记成「本机的文件」，和收到的文件分开放
        xhr.open('POST', '/api/files?name=' + encodeURIComponent(file.name) + '&direction=out');
        xhr.setRequestHeader('Content-Type', 'application/octet-stream');
        xhr.upload.onprogress = (event) => {
            if (!event.lengthComputable) return;
            const percent = Math.round((event.loaded / event.total) * 100);
            $('#upload-bar-fill').style.width = percent + '%';
            $('#upload-label').textContent = `${file.name} ${percent}%（${formatSize(event.loaded)} / ${formatSize(event.total)}）`;
        };
        xhr.onload = () => {
            if (xhr.status >= 200 && xhr.status < 300) {
                try { resolve(JSON.parse(xhr.responseText).file); } catch (e) { resolve(null); }
            }
            else {
                let message = `上传失败（${xhr.status}）`;
                try { message = JSON.parse(xhr.responseText).error || message; } catch (e) { /* 保留默认文案 */ }
                reject(new Error(message));
            }
        };
        xhr.onerror = () => reject(new Error('上传中断'));
        xhr.send(file);
    });
}

async function uploadFiles(fileList) {
    if (!fileList || fileList.length === 0) return;
    const bar = $('#upload-progress');
    bar.hidden = false;
    $('#upload-bar-fill').style.width = '0';
    let failed = 0;
    try {
        for (const file of fileList) {
            $('#upload-label').textContent = file.name;
            try {
                await uploadOne(file);
            } catch (err) {
                failed += 1;
                toast(`${file.name}：${err.message}`, 'error');
            }
        }
        await loadFiles();
        if (failed === 0) toast(`已保存 ${fileList.length} 个文件到本机`, 'ok');
    } finally {
        bar.hidden = true;
    }
}

/* 安卓 WebView 不支持 <input type=file>，统一走后端 SAF 选择器，选完直接入库。
   kind='image' 时只让系统列出图片（笔记「加图片」用），否则是全部文件。 */
async function pickFilesFromAndroid(kind) {
    const btn = kind === 'image' ? $('#btn-note-image') : $('#btn-pick');
    if (btn) btn.disabled = true;
    try {
        const data = await api('/api/pick-file', { method: 'POST', body: { kind: kind || '' } });
        if (data.cancelled || !data.files || data.files.length === 0) return null;
        await loadFiles();
        return data.files;
    } catch (err) {
        toast(err.message, 'error');
        return null;
    } finally {
        if (btn) btn.disabled = false;
    }
}

/* 笔记里的「加图片」：安卓走图片选择器，桌面仍用 <input type=file> */
async function addNoteImages() {
    if (!(state.info && state.info.can_pick_file)) {
        $('#note-image-input').click();
        return;
    }
    const files = await pickFilesFromAndroid('image');
    if (!files || files.length === 0) return;
    files.forEach((file) => state.editingImages.push({ id: file.id, name: file.name }));
    renderEditorImages();
    toast(`已添加 ${files.length} 张图片`, 'ok');
}

function isAndroid() {
    return !!(state.info && state.info.platform === 'Android');
}

async function onFileAction(id, act) {
    const file = state.files.find((f) => f.id === id);
    if (act === 'open') {
        try {
            const data = await api('/api/open-file', { method: 'POST', body: { file_id: id } });
            if (data.opened !== false) return;
            const openers = data.openers || [];
            if (openers.length === 0) {
                toast('这台设备上没有能打开这种文件的应用', 'error');
                return;
            }
            const pkg = await pickOpener(openers, '打开文件：' + ((file && file.name) || ''));
            if (!pkg) return;
            await api('/api/open-file', { method: 'POST', body: { file_id: id, package: pkg } });
        } catch (err) {
            toast(err.message, 'error');
        }
    } else if (act === 'locate') {
        try {
            const data = await api('/api/reveal', { method: 'POST', body: { file_id: id } });
            if (data.opened !== false) return;
            const openers = data.openers || [];
            if (openers.length === 0) {
                toast('这台设备上没有可用的文件管理器', 'error');
                return;
            }
            const pkg = await pickOpener(openers, '打开所在目录：' + (data.path || ''));
            if (!pkg) return;
            await api('/api/reveal', {
                method: 'POST',
                body: { file_id: id, package: pkg },
            });
        } catch (err) {
            toast(err.message, 'error');
        }
    } else if (act === 'download') {
        try {
            if (isAndroid()) {
                // 安卓 WebView 不处理 <a download>，交给后端复制到系统「下载」目录
                const data = await api(`/api/files/${encodeURIComponent(id)}/save`, {
                    method: 'POST',
                    body: {},
                });
                toast(`已保存到下载目录：${data.name || (file && file.name) || ''}`, 'ok');
                return;
            }
            const link = document.createElement('a');
            link.href = `/api/files/${encodeURIComponent(id)}/download`;
            link.download = (file && file.name) || '';
            document.body.appendChild(link);
            link.click();
            link.remove();
        } catch (err) {
            toast(err.message, 'error');
        }
    } else if (act === 'send') {
        try {
            await send({ file_id: id }, '文件');
        } catch (err) {
            toast(err.message, 'error');
        }
    } else if (act === 'delete') {
        try {
            await api('/api/files/' + encodeURIComponent(id), { method: 'DELETE' });
            await loadFiles();
            toast('已删除');
        } catch (err) {
            toast(err.message, 'error');
        }
    }
}

/* ---------------- 目录浏览与储存位置 ---------------- */

async function refreshInfo() {
    try {
        state.info = await api('/api/info');
    } catch (err) {
        // 拿不到就沿用旧值，不影响已经打开的面板
    }
}

function closeMkdirModal() {
    $('#modal-mkdir').hidden = true;
}

function openMkdirModal() {
    if (!dirState.path) {
        toast('先进入一个目录，再新建文件夹', 'error');
        return;
    }
    $('#mkdir-parent').textContent = '位置：' + dirState.path;
    $('#mkdir-name').value = '';
    $('#modal-mkdir').hidden = false;
    $('#mkdir-name').focus();
}

async function confirmMkdir() {
    const name = $('#mkdir-name').value.trim();
    if (!name) {
        toast('请输入文件夹名称', 'error');
        return;
    }
    try {
        await api('/api/browse/mkdir', {
            method: 'POST',
            body: { parent: dirState.path, name },
        });
        closeMkdirModal();
        toast(`已新建「${name}」`, 'ok');
        await browseTo(dirState.path);
    } catch (err) {
        toast(err.message, 'error');
    }
}

function openDirPicker() {
    dirState.mode = 'choose';
    // 从设置里点进来时先把设置收起来，避免两层弹窗叠在一起
    dirState.fromSettings = !$('#modal-settings').hidden;
    $('#modal-settings').hidden = true;
    $('#dir-title').textContent = '选择储存目录';
    $('#btn-dir-choose').hidden = false;
    $('#dir-mode-hint').textContent = '进入目标目录后点「选择此目录」';
    const current = state.saveRootRaw || ((state.info && state.info.save_root) || {}).path || '';
    browseTo(current);
    $('#modal-dir').hidden = false;
}

function closeDirModal() {
    $('#modal-dir').hidden = true;
    if (dirState.fromSettings) {
        $('#modal-settings').hidden = false;
        dirState.fromSettings = false;
    }
}

function openDirBrowser() {
    dirState.mode = 'browse';
    $('#dir-title').textContent = '储存目录';
    $('#btn-dir-choose').hidden = true;
    $('#dir-mode-hint').textContent = '点文件可下载查看';
    const current = ((state.info && state.info.save_root) || {}).path || '';
    browseTo(current);
    $('#modal-dir').hidden = false;
}

async function browseTo(path) {
    try {
        const query = path ? '?path=' + encodeURIComponent(path) : '';
        const data = await api('/api/browse' + query);
        dirState.path = data.path || '';
        dirState.parent = data.parent || '';
        dirState.roots = data.roots || [];
        renderBrowse(data);
    } catch (err) {
        toast(err.message, 'error');
    }
}

function renderBrowse(data) {
    $('#dir-path').textContent = data.path || '选一个起始位置';
    $('#btn-dir-up').disabled = !data.path || !data.parent;
    const rows = [];
    if (!data.path) {
        (data.roots || []).forEach((root) => {
            rows.push(`<li class="dir-item" data-path="${escapeHtml(root.path)}">
                <span class="dir-icon">&#9656;</span>
                <span class="dir-name">${escapeHtml(root.name)}</span>
            </li>`);
        });
    } else {
        (data.dirs || []).forEach((dir) => {
            rows.push(`<li class="dir-item" data-path="${escapeHtml(dir.path)}">
                <span class="dir-icon">&#9656;</span>
                <span class="dir-name">${escapeHtml(dir.name)}</span>
            </li>`);
        });
        (data.files || []).forEach((file) => {
            const href = '/api/browse-file?path=' + encodeURIComponent(file.path || '');
            rows.push(`<li class="dir-item is-file">
                <span class="dir-icon">&#183;</span>
                <a class="dir-name" href="${escapeHtml(href)}" download="${escapeHtml(file.name)}">${escapeHtml(file.name)}</a>
                <span class="muted">${formatSize(file.size)}</span>
            </li>`);
        });
        if (rows.length === 0) {
            rows.push('<li class="empty">这个目录是空的</li>');
        }
    }
    $('#dir-list').innerHTML = rows.join('');
}

async function chooseCurrentDir() {
    if (!dirState.path) {
        toast('先点进一个目录再选', 'error');
        return;
    }
    try {
        const data = await api('/api/settings', {
            method: 'POST',
            body: { save_root: dirState.path },
        });
        state.saveRootRaw = data.save_root || '';
        await refreshInfo();
        renderSaveRoot(data.save_root_info || {});
        dirState.fromSettings = false;
        $('#modal-dir').hidden = true;
        $('#modal-settings').hidden = false;
        toast('储存目录已更新，之后收到的文件会存到这里', 'ok');
    } catch (err) {
        toast(err.message, 'error');
    }
}

/* 选择打开方式（安卓）：后端返回可用的外部应用，用户点哪个就用哪个打开 */
let openWithResolver = null;

function pickOpener(openers, targetLabel) {
    $('#openwith-target').textContent = targetLabel || '';
    $('#openwith-list').innerHTML = openers.map((item) => `
        <button type="button" class="btn openwith-item" data-pkg="${escapeHtml(item.package)}">
            ${escapeHtml(item.label || item.package)}
        </button>`).join('');
    $('#modal-openwith').hidden = false;
    return new Promise((resolve) => { openWithResolver = resolve; });
}

function closeOpenWith(pkg) {
    $('#modal-openwith').hidden = true;
    const resolve = openWithResolver;
    openWithResolver = null;
    if (resolve) resolve(pkg);
}

async function openStorageDir() {
    // 桌面：系统文件管理器直接开。安卓：先拿到外部应用列表，弹窗选一个打开；
    // 没有可用应用时退回应用内浏览页
    const fallback = () => {
        if (!$('#modal-settings').hidden) {
            dirState.fromSettings = true;
            $('#modal-settings').hidden = true;
        }
        openDirBrowser();
    };
    try {
        const data = await api('/api/reveal', { method: 'POST', body: {} });
        if (data.opened !== false) return;
        const openers = data.openers || [];
        if (openers.length > 0) {
            const pkg = await pickOpener(openers, '打开储存目录：' + (data.path || ''));
            if (!pkg) return;
            const result = await api('/api/reveal', {
                method: 'POST',
                body: { package: pkg },
            });
            if (result.opened !== false) return;
            toast('用这个应用没能打开，已切换到应用内浏览', 'error');
            fallback();
            return;
        }
    } catch (err) {
        toast(err.message, 'error');
        return;
    }
    fallback();
}

/* ---------------- 设置 ---------------- */

async function openSettings() {
    try {
        const data = await api('/api/settings');
        $('#set-name').value = data.device_name || '';
        $('#set-code').value = data.pairing_code || '';
        // 旧版本可能存过 :private:，现在没有这个选项了，按默认位置处理
        const info = state.info || {};
        $('#about-version').textContent = 'v' + (info.version || '—');
        if (info.homepage) $('#about-home').dataset.url = info.homepage;
        $('#about-update-msg').textContent = '';

        state.saveRootRaw = (data.save_root === ':private:' ? '' : data.save_root) || '';
        renderSaveRoot(data.save_root_info || (state.info && state.info.save_root) || {});
        $('#modal-settings').hidden = false;
        // 不自动 focus 设备名输入框：手机上打开设置会立刻弹出键盘挡住下半部分
    } catch (err) {
        toast(err.message, 'error');
    }
}

function renderSaveRoot(info) {
    const input = $('#set-save-root');
    const raw = state.saveRootRaw;
    // 空值表示用默认位置，靠 placeholder 把默认路径显示出来
    input.value = raw || '';
    input.placeholder = info.default || '默认位置';

    const label = raw ? '自定义位置' : '默认位置';
    const path = raw || info.default || '';
    const cats = (info.categories || []).join(' · ');
    const dirs = info.direction_dirs || {};
    const dirNames = [dirs.in, dirs.out]
        .filter(Boolean)
        .map((item) => String(item).split(/[\\/]/).pop())
        .join(' / ');
    const split = dirNames ? `\n先分成「${dirNames}」，各自再按类型分：${cats}`
        : (cats ? `\n会按类型分到：${cats}` : '');
    $('#save-root-hint').textContent = `${label}：${path}${split}`;
    $('#save-root-hint').style.whiteSpace = 'pre-line';
}

async function saveSettings() {
    try {
        await api('/api/settings', {
            method: 'POST',
            body: {
                device_name: $('#set-name').value.trim(),
                pairing_code: $('#set-code').value.trim(),
                save_root: state.saveRootRaw,
            },
        });
        $('#modal-settings').hidden = true;
        await boot();
        toast('设置已保存', 'ok');
    } catch (err) {
        toast(err.message, 'error');
    }
}

/* ---------------- 启动与事件绑定 ---------------- */

async function boot() {
    try {
        state.info = await api('/api/info');
        $('#self-name').textContent = state.info.name;
        $('#self-addr').textContent = `${state.info.host}:${state.info.port}`;
        $('#self-ver').textContent = 'v' + (state.info.version || '');
        $('#manual-addr').placeholder = `地址，如 192.168.1.9:${state.info.port}`;
        document.title = state.info.name + ' · MoeTransfer';
        // 手机上没有拖拽，隐藏拖放区（CSS 用 body.is-mobile #dropzone 控制）
        document.body.classList.toggle('is-mobile', state.info.platform === 'Android');
    } catch (err) {
        $('#self-addr').textContent = '服务未就绪';
    }
    try {
        await Promise.all([loadNotes(), loadFiles()]);
    } catch (err) {
        toast(err.message, 'error');
    }
    scanPeers();
}

function bindEvents() {
    $('#btn-rescan').addEventListener('click', scanPeers);
    $('#btn-manual-add').addEventListener('click', addPeerManually);
    $('#manual-addr').addEventListener('keydown', (event) => {
        if (event.key === 'Enter') addPeerManually();
    });
    $('#btn-settings').addEventListener('click', openSettings);
    $('#btn-settings-cancel').addEventListener('click', () => { $('#modal-settings').hidden = true; });
    $('#btn-settings-save').addEventListener('click', saveSettings);

    async function openExternal(url) {
        if (!url) return;
        try {
            await api('/api/open-url', { method: 'POST', body: { url } });
        } catch (err) {
            toast(err.message, 'error');
        }
    }

    $('#about-home').addEventListener('click', (event) => {
        event.preventDefault();
        openExternal(event.currentTarget.dataset.url || (state.info && state.info.homepage));
    });

    $('#btn-check-update').addEventListener('click', async () => {
        const btn = $('#btn-check-update');
        const msg = $('#about-update-msg');
        btn.disabled = true;
        btn.textContent = '检查中…';
        msg.textContent = '';
        try {
            const result = await api('/api/update');
            if (result.error) {
                msg.textContent = result.message || '查询失败';
            } else if (result.has_update) {
                msg.innerHTML = `发现新版本 <b>${escapeHtml(result.latest)}</b>，`;
                const link = document.createElement('a');
                link.href = '#';
                link.className = 'about-link';
                link.textContent = '去下载';
                link.addEventListener('click', (event) => {
                    event.preventDefault();
                    openExternal(result.url);
                });
                msg.appendChild(link);
            } else {
                msg.textContent = result.message || '已经是最新版本';
            }
        } catch (err) {
            msg.textContent = err.message;
        } finally {
            btn.disabled = false;
            btn.textContent = '检查更新';
        }
    });
    $('#set-save-root').addEventListener('input', (event) => {
        // 手动输入即视为自定义位置
        state.saveRootRaw = event.target.value.trim();
        $('#save-root-hint').textContent = state.saveRootRaw
            ? `自定义位置：${state.saveRootRaw}`
            : '默认位置';
    });

    $('#btn-root-default').addEventListener('click', async () => {
        state.saveRootRaw = '';
        renderSaveRoot((state.info && state.info.save_root) || {});
    });

    // 先把输入框里的位置落库（没改就是原值），再打开
    $('#btn-reveal').addEventListener('click', async () => {
        const btn = $('#btn-reveal');
        btn.disabled = true;
        try {
            await api('/api/settings', {
                method: 'POST',
                body: { save_root: state.saveRootRaw },
            });
            await refreshInfo();
            await openStorageDir();
        } catch (err) {
            toast(err.message, 'error');
        } finally {
            btn.disabled = false;
        }
    });

    $('#btn-choose-root').addEventListener('click', openDirPicker);
    $('#btn-open-dir').addEventListener('click', openStorageDir);

    $('#dir-list').addEventListener('click', (event) => {
        const item = event.target.closest('li.dir-item[data-path]');
        if (!item) return;
        browseTo(item.dataset.path);
    });
    $('#btn-dir-up').addEventListener('click', () => {
        if (dirState.parent) browseTo(dirState.parent);
    });
    $('#btn-dir-roots').addEventListener('click', () => browseTo(''));
    $('#btn-dir-mkdir').addEventListener('click', openMkdirModal);
    $('#btn-mkdir-cancel').addEventListener('click', closeMkdirModal);
    $('#btn-mkdir-ok').addEventListener('click', confirmMkdir);
    $('#mkdir-name').addEventListener('keydown', (event) => {
        if (event.key === 'Enter') confirmMkdir();
    });
    $('#btn-dir-cancel').addEventListener('click', closeDirModal);
    $('#btn-dir-choose').addEventListener('click', chooseCurrentDir);

    $('#btn-note-save').addEventListener('click', saveNote);
    $('#btn-note-cancel').addEventListener('click', resetEditor);
    document.addEventListener('keydown', (event) => {
        if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') saveNote();
    });

    $('#peer-list').addEventListener('click', (event) => {
        const item = event.target.closest('li[data-id]');
        if (!item) return;
        state.peerId = item.dataset.id === state.peerId ? null : item.dataset.id;
        renderPeers();
    });

    $('#note-list').addEventListener('click', (event) => {
        const btn = event.target.closest('button[data-act]');
        if (btn) {
            onNoteAction(btn.closest('li').dataset.id, btn.dataset.act);
            return;
        }
        // 点正文区域看全文；点图片交给放大逻辑，不重复弹窗
        if (event.target.closest('.thumb-view, .thumb-del, .thumb-edit, .thumb')) return;
        const open = event.target.closest('[data-open]');
        if (open) openNoteView(open.dataset.open);
    });

    $('#btn-note-view-close').addEventListener('click', closeNoteView);
    $('#modal-note').addEventListener('click', (event) => {
        if (event.target.id === 'modal-note') closeNoteView();
    });
    $('#btn-note-view-edit').addEventListener('click', (event) => {
        const id = event.currentTarget.dataset.id;
        closeNoteView();
        onNoteAction(id, 'edit');
    });
    $('#btn-note-view-send').addEventListener('click', async (event) => {
        try {
            await send({ note_id: event.currentTarget.dataset.id }, '笔记');
            closeNoteView();
        } catch (err) {
            toast(err.message, 'error');
        }
    });

    // 两组列表共用一套事件委托
    $('#panel-files').addEventListener('click', (event) => {
        const btn = event.target.closest('button[data-act]');
        if (!btn) return;
        const item = btn.closest('li[data-id]');
        if (item) onFileAction(item.dataset.id, btn.dataset.act);
    });

    document.querySelectorAll('.tab').forEach((tab) => {
        tab.addEventListener('click', () => {
            document.querySelectorAll('.tab').forEach((t) => t.classList.toggle('is-active', t === tab));
            const name = tab.dataset.tab;
            $('#panel-notes').hidden = name !== 'notes';
            $('#panel-files').hidden = name !== 'files';
        });
    });

    $('#btn-note-image').addEventListener('click', addNoteImages);
    $('#note-image-input').addEventListener('change', (event) => {
        addImages(event.target.files);
        event.target.value = '';
    });

    $('#note-images').addEventListener('click', (event) => {
        const editBtn = event.target.closest('.thumb-edit');
        if (editBtn) {
            const item = state.editingImages.find((img) => img.id === editBtn.dataset.id);
            if (item) openImageEditor(item);
            return;
        }
        const btn = event.target.closest('.thumb-del');
        if (!btn) return;
        state.editingImages = state.editingImages.filter((img) => img.id !== btn.dataset.id);
        renderEditorImages();
    });

    $('#imgedit-rot-l').addEventListener('click', () => {
        imgEdit.rot = (imgEdit.rot + 270) % 360;
        drawImageEdit();
    });
    $('#imgedit-rot-r').addEventListener('click', () => {
        imgEdit.rot = (imgEdit.rot + 90) % 360;
        drawImageEdit();
    });
    $('#imgedit-flip-h').addEventListener('click', () => {
        imgEdit.flipH = !imgEdit.flipH;
        drawImageEdit();
    });
    $('#imgedit-flip-v').addEventListener('click', () => {
        imgEdit.flipV = !imgEdit.flipV;
        drawImageEdit();
    });
    $('#imgedit-cancel').addEventListener('click', () => { $('#modal-imgedit').hidden = true; });
    $('#imgedit-save').addEventListener('click', saveImageEdit);

    // 截图后直接粘贴进笔记：这是最常用的路径
    $('#note-content').addEventListener('paste', (event) => {
        const items = Array.from(event.clipboardData && event.clipboardData.files || []);
        const images = items.filter((f) => f.type.startsWith('image/'));
        if (images.length > 0) {
            event.preventDefault();
            addImages(images);
        }
    });

    $('#btn-pick').addEventListener('click', async () => {
        if (state.info && state.info.can_pick_file) {
            const files = await pickFilesFromAndroid('');
            if (files && files.length) toast(`已保存 ${files.length} 个文件到本机`, 'ok');
            return;
        }
        $('#file-input').click();
    });
    $('#file-input').addEventListener('change', (event) => {
        uploadFiles(Array.from(event.target.files || []));
        event.target.value = '';
    });

    $('#btn-export-notes').addEventListener('click', async () => {
        if (isAndroid()) {
            try {
                const data = await api('/api/notes/export?save=1');
                toast(`已导出到下载目录：${data.path}`, 'ok');
            } catch (err) {
                toast(err.message, 'error');
            }
            return;
        }
        const link = document.createElement('a');
        link.href = '/api/notes/export';
        link.download = '';
        document.body.appendChild(link);
        link.click();
        link.remove();
        toast('正在导出笔记 zip，留意浏览器的下载', 'ok');
    });

    // 触摸操作后主动去掉焦点：长按松手后按钮不该残留蓝色焦点框
    const blurAfterTouch = (event) => {
        const target = event.target;
        if (!target || !target.closest) return;
        const btn = target.closest('button, a, .tab');
        if (!btn) return;
        if (event.pointerType && event.pointerType === 'mouse') return;
        btn.blur();
    };
    document.addEventListener('pointerup', blurAfterTouch, true);
    document.addEventListener('touchend', blurAfterTouch, true);

    const zone = $('#dropzone');
    ['dragenter', 'dragover'].forEach((type) => zone.addEventListener(type, (event) => {
        event.preventDefault();
        zone.classList.add('is-over');
    }));
    ['dragleave', 'drop'].forEach((type) => zone.addEventListener(type, (event) => {
        event.preventDefault();
        zone.classList.remove('is-over');
    }));
    zone.addEventListener('drop', (event) => {
        const files = Array.from(event.dataTransfer.files || []);
        uploadFiles(files);
    });

    // 点缩略图放大看，图片传送场景里这一步很常用
    document.addEventListener('click', (event) => {
        if (event.target.closest && event.target.closest('.thumb-del, .thumb-edit')) return;
        const img = event.target.closest && event.target.closest('.thumb-view, .thumb img');
        if (img) {
            const viewer = document.createElement('div');
            viewer.className = 'viewer';
            viewer.innerHTML = `<img src="${img.src}" alt="">`;
            viewer.addEventListener('click', () => viewer.remove());
            document.body.appendChild(viewer);
            return;
        }
        const overlay = event.target.closest && event.target.closest('.viewer');
        if (overlay) overlay.remove();
    });

    $('#openwith-list').addEventListener('click', (event) => {
        const btn = event.target.closest('button[data-pkg]');
        if (btn) closeOpenWith(btn.dataset.pkg);
    });
    $('#btn-openwith-cancel').addEventListener('click', () => closeOpenWith(null));

    $('#btn-code-cancel').addEventListener('click', () => closeCodeModal(null));
    $('#btn-code-save').addEventListener('click', () => closeCodeModal($('#code-input').value.trim()));
    $('#code-input').addEventListener('keydown', (event) => {
        if (event.key === 'Enter') closeCodeModal($('#code-input').value.trim());
    });
}

bindEvents();
boot().then(() => {
    // 支持 #settings 直达设置，排查问题时省一次点击
    if (location.hash === '#settings') openSettings();
    if (location.hash.startsWith('#note=')) openNoteView(location.hash.slice(6));
});
