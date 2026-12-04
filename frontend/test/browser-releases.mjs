// Give CANVAS_URL an isolated authoring service. This acceptance publishes workflows and creates reports.
import assert from 'node:assert/strict';
import { chromium } from 'playwright';

const browser = await chromium.launch({ headless: true });
const author = await browser.newPage({ viewport: { width: 1600, height: 960 } });
const reader = await browser.newContext({ viewport: { width: 1280, height: 900 } });
const canvasURL = process.env.CANVAS_URL || 'http://127.0.0.1:8765/';
const topic = '城市轨道周报';
const material = '二号线完成了本周联调。';
const errors = [];
const button = (page, name) => page.getByRole('button', { name, exact: true });
const label = (page, name) => page.getByLabel(name, { exact: true });

function watch(page) {
  page.setDefaultTimeout(10000);
  page.on('pageerror', (error) => errors.push(error.message));
}

async function exchange(page, path, method, act) {
  const [response] = await Promise.all([
    page.waitForResponse((r) => new URL(r.url()).pathname === path && r.request().method() === method),
    act(),
  ]);
  const data = await response.json();
  assert.ok(response.ok(), response.status() + ' ' + JSON.stringify(data));
  return data;
}

function openReleases() {
  return exchange(author, '/api/releases', 'GET', () => button(author, '应用发布').click());
}
function compile() {
  return exchange(author, '/api/compile', 'POST', () => button(author, '编译校验').click());
}

async function publish(digest) {
  const { releases } = await openReleases();
  const existing = releases.find((release) => release.program_sha256 === digest);
  const release = existing || await exchange(author, '/api/releases', 'POST', () => button(author, '发布当前版本').click());
  assert.equal(release.program_sha256, digest);
  const link = author.getByRole('link', { name: '打开应用 v' + release.version, exact: true });
  await link.waitFor();
  assert.equal(await link.getAttribute('href'), release.url);
  assert.equal(new URL(release.url, canvasURL).pathname, '/apps/report-assistant/v/' + release.version);
  assert.equal(await button(author, '发布当前版本').isDisabled(), true);
  await button(author, '关闭发布面板').click();
  return release;
}

async function openApp(release) {
  const page = await reader.newPage();
  watch(page);
  page.on('request', (r) => {
    const path = new URL(r.url()).pathname;
    if (['/api/releases', '/api/workflow', '/api/compile', '/api/plugins'].includes(path)) {
      errors.push('User application requested authoring API ' + path);
    }
  });
  const path = '/api/apps/report-assistant/v/' + release.version;
  const contract = await exchange(page, path, 'GET', () => page.goto(new URL(release.url, canvasURL).href));
  assert.equal(contract.program_sha256, release.program_sha256);
  assert.equal(contract.version, release.version);
  assert.equal(await button(page, '编译校验').count(), 0);
  return { page, path, contract };
}

async function start({ page, path }, format = 'text') {
  await label(page, '报告主题').fill(topic);
  await label(page, '参考材料').fill(material);
  await page.getByRole('radio', { name: format === 'text' ? '纯文本' : 'Word 文档', exact: true }).check();
  const preview = await exchange(page, path + '/runs', 'POST', () => button(page, '生成初稿').click());
  assert.equal(preview.status, 'waiting');
  assert.equal(preview.candidate.tag, format);
  await page.waitForURL((url) => url.searchParams.get('run') === preview.run_id);
  await page.locator('.paper h3').waitFor();
  return preview;
}

async function confirm({ page, path }, preview) {
  const result = await exchange(page, path + '/runs/' + preview.run_id + '/confirm', 'POST',
    () => button(page, '确认交付').click());
  assert.equal(result.status, 'completed');
  assert.deepEqual(result.binding, preview.binding);
  assert.deepEqual(result.candidate, preview.candidate);
  await page.getByText('交付已验收', { exact: true }).waitFor();
}

try {
  watch(author);
  await author.goto(canvasURL);
  await openReleases();
  assert.equal(await button(author, '发布当前版本').isDisabled(), true);
  await button(author, '关闭发布面板').click();
  const original = await publish((await compile()).program_sha256);
  const waitingApp = await openApp(original);
  const waiting = await start(waitingApp);
  assert.equal(waiting.candidate.payload, topic + '\n' + material);

  // On the text branch, insert a writer and wire its output into preview instead of the incoming draft.
  await button(author, '连线').click();
  await button(author, '编辑连线 choose.text → wait_text').click();
  await label(author, '调用资源').selectOption('write@2');
  await button(author, '插入调用').click();
  const inserted = 'call_write_2';
  await button(author, '适应画布').click();
  await author.locator('[data-node-id="' + inserted + '"] .node-name').click();
  await label(author, '调用参数 topic').selectOption('$draft.title');
  await button(author, '连线').click();
  await button(author, '编辑连线 ' + inserted + '.next → wait_text').click();
  await label(author, '输入端口 draft').selectOption('$out');
  await openReleases();
  assert.equal(await button(author, '发布当前版本').isDisabled(), true);
  await author.getByRole('link', { name: '打开应用 v' + original.version, exact: true }).waitFor();
  await button(author, '关闭发布面板').click();
  const edited = await publish((await compile()).program_sha256);
  assert.notEqual(edited.program_sha256, original.program_sha256);
  assert.notEqual(edited.version, original.version);
  assert.notEqual(edited.url, original.url);

  // The old instance still owns the exact waiting candidate, including its payload and confirmation evidence.
  const savedURL = waitingApp.page.url();
  const recovered = await exchange(waitingApp.page, waitingApp.path + '/runs/' + waiting.run_id, 'GET',
    () => waitingApp.page.reload());
  assert.equal(waitingApp.page.url(), savedURL);
  assert.deepEqual(recovered.binding, waiting.binding);
  assert.deepEqual(recovered.candidate, waiting.candidate);
  assert.equal(await waitingApp.page.locator('.paper p').innerText(), waiting.candidate.payload);
  await confirm(waitingApp, waiting);
  console.log('PASS: a waiting report survives rewiring, a new publication and a page reload; confirmation delivers its exact preview.');

  const revisedApp = await openApp(edited);
  const newer = await start(revisedApp);
  assert.equal(newer.candidate.payload, topic + '（初稿）\n' + material);
  assert.equal(await revisedApp.page.locator('.paper p').innerText(), newer.candidate.payload);
  await confirm(revisedApp, newer);

  const oldApp = await openApp(original);
  const old = await start(oldApp);
  assert.equal(old.candidate.payload, waiting.candidate.payload);
  const note = '请补充对下一轮联调的说明。';
  await label(oldApp.page, '修改意见').fill(note);
  const revision = await exchange(oldApp.page, oldApp.path + '/runs/' + old.run_id + '/actions', 'POST',
    () => button(oldApp.page, '提交修改').click());
  assert.notEqual(revision.binding.candidate_id, old.binding.candidate_id);
  assert.equal(revision.candidate.source.derived_from, old.binding.source_revision);
  assert.ok(revision.candidate.payload.includes(note));
  await confirm(oldApp, revision);
  console.log('PASS: after publishing the edited connection, new runs on each version obey its own wiring; the original version still revises reports.');

  const word = oldApp.contract.formats.find((format) => format.value === 'docx');
  if (process.env.CANVAS_REQUIRE_WORD === '1') assert.ok(word?.available, 'Word must be bound for this acceptance.');
  if (word?.available) {
    const wordApp = await openApp(original);
    const preview = await start(wordApp, 'docx');
    assert.equal(await wordApp.page.locator('.paper h3').innerText(), preview.candidate.source.value.title);
    assert.equal(Buffer.from(preview.candidate.payload.data, 'base64').toString('ascii', 0, 2), 'PK');
    await confirm(wordApp, preview);
    console.log('PASS: the standalone app renders and confirms Word from the bound plugin.');
  }
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
