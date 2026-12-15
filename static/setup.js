'use strict';
const $ = id => document.getElementById(id);

async function postJson(path, body) {
  const r = await fetch(path, {
    method: 'POST',
    headers: {'Content-Type': 'application/json', Accept: 'application/json'},
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok || data.error) throw new Error(data.error || '请求失败');
  return data;
}

$('s-test-ol').addEventListener('click', async () => {
  const btn = $('s-test-ol');
  btn.disabled = true;
  $('s-test-msg').textContent = '正在测试 OpenList 连接…';
  try {
    const r = await postJson('/api/setup/test-openlist', {
      openlist_url: $('s-openlist-url').value.trim(),
      openlist_token: $('s-openlist-token').value.trim(),
      nas_destination: $('s-nas-movie').value.trim(),
    });
    $('s-test-msg').textContent = r.message || '连接成功';
  } catch (err) {
    $('s-test-msg').textContent = err.message;
  } finally {
    btn.disabled = false;
  }
});

$('setup-form').addEventListener('submit', async e => {
  e.preventDefault();
  const btn = $('s-submit');
  btn.disabled = true;
  $('s-error').textContent = '';
  try {
    await postJson('/api/setup/complete', {
      username: $('s-user').value.trim(),
      password: $('s-pass').value,
      openlist_url: $('s-openlist-url').value.trim(),
      openlist_token: $('s-openlist-token').value.trim(),
      nas_destination: $('s-nas-movie').value.trim(),
      nas_tv_destination: $('s-nas-tv').value.trim(),
      pansou_url: $('s-pansou-url').value.trim(),
      pansou_username: $('s-pansou-user').value.trim(),
      pansou_password: $('s-pansou-pass').value,
      qbittorrent_url: $('s-qbit-url').value.trim(),
      qbittorrent_username: $('s-qbit-user').value.trim(),
      qbittorrent_password: $('s-qbit-pass').value,
    });
    location.href = '/';
  } catch (err) {
    $('s-error').textContent = err.message;
    btn.disabled = false;
  }
});
