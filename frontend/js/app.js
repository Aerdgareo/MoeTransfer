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
    const port = Number(portText) || 8787;
    if (!host) {
        toast('地址格式不对，应该像 192.168.1.9:8787', 'error');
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
            <img src="${imageUrl(img.id)}" alt="">
            <button type="button" class="thumb-del" data-id="${escapeHtml(img.id)}" title="移除">&times;</button>
        </span>`).join('');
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

function renderFiles() {
    const list = $('#file-list');
    if (state.files.length === 0) {
        list.innerHTML = '<li class="empty">还没有文件。上面选一个传上来，它只存在本机。</li>';
        return;
    }
    list.innerHTML = state.files.map((file) => `
        <li class="item" data-id="${escapeHtml(file.id)}">
            <div class="item-main">
                <p class="item-title">${escapeHtml(file.name)}</p>
                <div class="item-meta">
                    <span>${formatSize(file.size)}</span>
                    <span>${escapeHtml(formatTime(file.created_at))}</span>
                    ${file.peer ? `<span>来自 ${escapeHtml(file.peer)}</span>` : ''}
                </div>
            </div>
            <div class="item-actions">
                <button class="btn btn-sm" data-act="send">发送</button>
                <a class="btn btn-sm" href="/api/files/${encodeURIComponent(file.id)}/download"
                   download="${escapeHtml(file.name)}">下载</a>
                <button class="btn btn-sm btn-danger" data-act="delete">删除</button>
            </div>
        </li>`).join('');
}

async function loadFiles() {
    const data = await api('/api/files');
    state.files = data.files || [];
    renderFiles();
}

function uploadOne(file) {
    return new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open('POST', '/api/files?name=' + encodeURIComponent(file.name));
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

async function pickFilesFromAndroid() {
    const btn = $('#btn-pick');
    btn.disabled = true;
    try {
        // 安卓 WebView 不支持 <input type=file>，走后端 SAF 选择器，选完直接入库
        const data = await api('/api/pick-file', { method: 'POST' });
        if (data.cancelled || !data.files || data.files.length === 0) return;
        await loadFiles();
        toast(`已保存 ${data.files.length} 个文件到本机`, 'ok');
    } catch (err) {
        toast(err.message, 'error');
    } finally {
        btn.disabled = false;
    }
}

async function onFileAction(id, act) {
    if (act === 'send') {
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

/* ---------------- 设置 ---------------- */

async function openSettings() {
    try {
        const data = await api('/api/settings');
        $('#set-name').value = data.device_name || '';
        $('#set-code').value = data.pairing_code || '';
        // 旧版本可能存过 :private:，现在没有这个选项了，按默认位置处理
        const info = state.info || {};
        $('#about-version').textContent = 'v' + (info.version || '—');
        if (info.author) $('#about-author').textContent = info.author;
        if (info.author_url) $('#about-author').dataset.url = info.author_url;
        if (info.homepage) $('#about-home').dataset.url = info.homepage;
        $('#about-update-msg').textContent = '';

        state.saveRootRaw = (data.save_root === ':private:' ? '' : data.save_root) || '';
        renderSaveRoot(data.save_root_info || (state.info && state.info.save_root) || {});
        if (state.info) {
            // 三个点就是「打开目录」，安卓打不开文件管理器，隐藏
            $('#btn-reveal').hidden = !state.info.can_reveal;
        }
        $('#modal-settings').hidden = false;
        $('#set-name').focus();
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
    $('#save-root-hint').textContent = `${label}：${path}${cats ? '\n会按类型分到：' + cats : ''}`;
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
        document.title = state.info.name + ' · MoeTransfer';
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

    // 三个点：把输入框里的位置落库（没改就是原值），再在文件管理器里打开
    $('#btn-reveal').addEventListener('click', async () => {
        const btn = $('#btn-reveal');
        btn.disabled = true;
        try {
            await api('/api/settings', {
                method: 'POST',
                body: { save_root: state.saveRootRaw },
            });
            await api('/api/reveal', { method: 'POST', body: {} });
        } catch (err) {
            toast(err.message, 'error');
        } finally {
            btn.disabled = false;
        }
    });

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
        if (event.target.classList.contains('thumb-view')) return;
        const open = event.target.closest('[data-open]');
        if (open) openNoteView(open.dataset.open);
    });

    async function openExternal(url) {
        if (!url) return;
        try {
            await api('/api/open-url', { method: 'POST', body: { url } });
        } catch (err) {
            toast(err.message, 'error');
        }
    }

    $('#about-author').addEventListener('click', (event) => {
        event.preventDefault();
        openExternal(event.currentTarget.dataset.url);
    });
    $('#about-home').addEventListener('click', (event) => {
        event.preventDefault();
        openExternal(event.currentTarget.dataset.url);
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

    $('#file-list').addEventListener('click', (event) => {
        const btn = event.target.closest('button[data-act]');
        if (!btn) return;
        onFileAction(btn.closest('li').dataset.id, btn.dataset.act);
    });

    document.querySelectorAll('.tab').forEach((tab) => {
        tab.addEventListener('click', () => {
            document.querySelectorAll('.tab').forEach((t) => t.classList.toggle('is-active', t === tab));
            const name = tab.dataset.tab;
            $('#panel-notes').hidden = name !== 'notes';
            $('#panel-files').hidden = name !== 'files';
        });
    });

    $('#btn-note-image').addEventListener('click', () => $('#note-image-input').click());
    $('#note-image-input').addEventListener('change', (event) => {
        addImages(event.target.files);
        event.target.value = '';
    });

    $('#note-images').addEventListener('click', (event) => {
        const btn = event.target.closest('.thumb-del');
        if (!btn) return;
        state.editingImages = state.editingImages.filter((img) => img.id !== btn.dataset.id);
        renderEditorImages();
    });

    // 截图后直接粘贴进笔记：这是最常用的路径
    $('#note-content').addEventListener('paste', (event) => {
        const items = Array.from(event.clipboardData && event.clipboardData.files || []);
        const images = items.filter((f) => f.type.startsWith('image/'));
        if (images.length > 0) {
            event.preventDefault();
            addImages(images);
        }
    });

    $('#btn-pick').addEventListener('click', () => {
        if (state.info && state.info.can_pick_file) {
            pickFilesFromAndroid();
            return;
        }
        $('#file-input').click();
    });
    $('#file-input').addEventListener('change', (event) => {
        uploadFiles(Array.from(event.target.files || []));
        event.target.value = '';
    });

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
        const img = event.target.closest('.thumb-view');
        if (img) {
            const viewer = document.createElement('div');
            viewer.className = 'viewer';
            viewer.innerHTML = `<img src="${img.src}" alt="">`;
            viewer.addEventListener('click', () => viewer.remove());
            document.body.appendChild(viewer);
            return;
        }
        const overlay = event.target.closest('.viewer');
        if (overlay) overlay.remove();
    });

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
