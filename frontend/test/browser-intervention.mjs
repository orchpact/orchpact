// The Python launcher provisions a disposable database, workspace roles, model and Word plugin.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { readFile } from 'node:fs/promises';
import { chromium } from 'playwright';

const canvas = new URL(process.env.CANVAS_URL);
assert.equal(canvas.origin, 'http://127.0.0.1:' + canvas.port);
canvas.searchParams.set('app', 'doc08-review');
const base = '/api/applications/doc08-review';
const button = (page, name) => page.getByRole('button', { name, exact: true });
async function submit(page, label, path) {
  const [response] = await Promise.all([
    page.waitForResponse(r => r.request().method() === 'POST' && new URL(r.url()).pathname === path),
    button(page, label).click(),
  ]);
  const data = await response.json();
  assert.equal(response.status(), 200, path + ' ' + JSON.stringify(data));
  return { data, command: response.request().postDataJSON() };
}
async function appRequest(page, path, command) {
  return page.evaluate(async ({ path, command }) => {
    const response = await fetch(path, command === undefined ? {} : {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-App-Token': document.querySelector('meta[name="app-token"]').content },
      body: JSON.stringify(command),
    });
    return { status: response.status, data: await response.json() };
  }, { path, command });
}
function grant(actor) {
  execFileSync(process.env.TEST_ADMIN_PYTHON, ['-m', 'orchpact', 'roles', 'grant',
    '--workspace', 'report-demo', '--actor', actor, '--role', 'recovery_reviewer'], { stdio: 'pipe' });
}
function link(reader, principal) {
  execFileSync(process.env.TEST_ADMIN_PYTHON, ['-m', 'orchpact', 'identities', 'link',
    '--workspace', 'report-demo', '--reader', reader, '--principal', principal], { stdio: 'pipe' });
}

const browser = await chromium.launch();
try {
  const errors = [];
  async function page() {
    // newPage creates a separate nonpersistent browser context, including its own actor cookie.
    const tab = await browser.newPage({ viewport: { width: 1512, height: 980 } });
    tab.on('pageerror', error => errors.push(error.message));
    tab.setDefaultTimeout(10000);
    return tab;
  }
  const author = await page(), owner = await page(), reviewer = await page(), unlinked = await page();
  await author.goto(canvas.href);
  const node = id => author.locator('[data-node-id="' + id + '"] .node-name');
  await node('collect').click();
  assert.equal(await author.getByLabel('处理人', { exact: true }).inputValue(), 'owner');
  await author.getByLabel('任务名称').fill('补交恢复演练证据');
  await node('review_material').click();
  await author.getByLabel('处理人', { exact: true }).selectOption('owner');
  await author.getByLabel('处理人', { exact: true }).selectOption('reviewer');
  await author.getByLabel('审核员角色').fill('recovery_reviewer');
  await author.getByLabel('任务名称').fill('核对恢复演练证据');
  const approveAction = author.getByRole('checkbox', { name: /approve/ });
  await approveAction.uncheck();
  await approveAction.check();
  const compiled = (await submit(author, '编译校验', base + '/compile')).data;
  assert.ok(compiled.program_sha256, JSON.stringify(compiled));
  await button(author, '试运行').click();
  await author.getByRole('dialog').getByRole('textbox').fill('试运行恢复项目');
  const trial = (await submit(author, '开始运行', base + '/runs')).data;
  assert.equal(trial.interaction.label, '补交恢复演练证据');
  assert.deepEqual(trial.interaction.actions, ['submit_material']);
  await button(author, '关闭试运行').click();
  await button(author, '发布试运行快照').click();
  const release = (await submit(author, '确认发布此快照', base + '/trials/' + trial.run_id + '/publish')).data;
  assert.equal(release.program_sha256, compiled.program_sha256);
  const path = '/api/apps/doc08-review/v/' + release.version;
  await owner.goto(release.url);
  await reviewer.goto(release.url);
  await reviewer.getByRole('link', { name: '审核待办' }).click();
  await reviewer.getByText('当前没有待审核任务。').waitFor();
  await unlinked.goto(release.url);
  await unlinked.getByRole('heading', { name: '登记使用身份' }).waitFor();
  assert.equal(await button(unlinked, '开始运行').count(), 0);
  const anonymous = await appRequest(unlinked, path + '/runs', { inputs: { project: '另一浏览器' } });
  assert.equal(anonymous.status, 403);
  const ownerInfo = (await appRequest(owner, path + '/me')).data;
  const reviewInfo = (await appRequest(reviewer, path + '/me')).data;
  assert.equal(ownerInfo.identity_required, true);
  assert.equal(ownerInfo.linked, false);
  assert.ok(ownerInfo.reader_id && reviewInfo.reader_id && ownerInfo.reader_id !== reviewInfo.reader_id);
  link(ownerInfo.reader_id, 'owner08');
  link(reviewInfo.reader_id, 'reviewer08');
  grant('account:reviewer08');
  grant('account:owner08'); // An owner who qualifies by role must still be excluded from their own reviews.
  await button(owner, '刷新身份').click();
  await button(reviewer, '刷新身份').click();
  assert.equal((await appRequest(owner, path + '/me')).data.actor_id, 'account:owner08');

  await owner.getByRole('textbox').fill('现场恢复演练');
  const started = (await submit(owner, '开始运行', path + '/runs')).data;
  const run = path + '/runs/' + started.run_id;
  assert.deepEqual(Object.keys(started.actions), ['submit_material']);
  const first = '演练材料第一版：恢复用时 40 分钟';
  await owner.getByLabel('提交材料', { exact: true }).fill(first);
  const sent = await submit(owner, '提交材料', run + '/actions');
  assert.equal(sent.data.can_act, false);
  assert.deepEqual(sent.data.actions, {});
  assert.equal(sent.data.candidate, undefined);
  await button(owner, '刷新进度').waitFor();
  assert.equal(await button(owner, '通过材料审核').count(), 0);
  assert.equal((await appRequest(owner, path + '/inbox')).data.items.length, 0);
  const duplicate = await appRequest(owner, run + '/actions', sent.command);
  assert.equal(duplicate.status, 200);
  assert.deepEqual(duplicate.data, sent.data);

  async function openTask() {
    await button(reviewer, '刷新待办').click();
    await reviewer.getByRole('link', { name: /核对恢复演练证据/ }).click();
    await reviewer.getByRole('heading', { name: '核对恢复演练证据' }).waitFor();
    return (await appRequest(reviewer, run)).data;
  }
  const review = await openTask();
  assert.equal(review.candidate.payload, first);
  await reviewer.getByText(first, { exact: true }).waitFor();
  const oldTaskUrl = reviewer.url();
  const early = await appRequest(owner, run + '/confirm', { kind: 'approve', fields: {},
    binding: review.binding, request_key: 'owner-cannot-approve' });
  assert.ok(early.status >= 400 && early.status < 500);
  const secondBrowser = (await appRequest(unlinked, path + '/me')).data.reader_id;
  link(secondBrowser, 'owner08');
  await button(unlinked, '刷新身份').click();
  assert.equal((await appRequest(unlinked, path + '/me')).data.actor_id, 'account:owner08');
  assert.deepEqual((await appRequest(unlinked, path + '/inbox')).data.items, []);
  const secondAttempt = await appRequest(unlinked, run + '/confirm', { kind: 'approve', fields: {},
    binding: review.binding, request_key: 'same-owner-second-browser' });
  assert.ok(secondAttempt.status >= 400 && secondAttempt.status < 500);
  const reason = '请补充恢复日志编号和校验结果。';
  await reviewer.getByLabel('退回补件', { exact: true }).fill(reason);
  const returned = await submit(reviewer, '退回补件', run + '/actions');
  assert.equal(returned.data.status, 'submitted');
  await reviewer.getByRole('heading', { name: '我的审核待办' }).waitFor();
  await button(owner, '刷新进度').click();
  await owner.getByText(reason, { exact: true }).waitFor();
  const revised = '演练材料第二版：日志 R02，数据校验通过。';
  await owner.getByLabel('提交材料', { exact: true }).fill(revised);
  await submit(owner, '提交材料', run + '/actions');
  // An old task link must not silently offer controls for the new wait on the same run.
  await reviewer.goto(oldTaskUrl);
  await reviewer.getByRole('alert').filter({ hasText: '待办已更新' }).waitFor();
  assert.equal(await button(reviewer, '通过材料审核').count(), 0);
  const revisedReview = await openTask();
  assert.equal(revisedReview.candidate.payload, revised);
  assert.notEqual(revisedReview.binding.wait_id, review.binding.wait_id);
  const stale = await appRequest(reviewer, run + '/confirm', { kind: 'approve', fields: {},
    binding: review.binding, request_key: 'stale-candidate' });
  assert.ok(stale.status >= 400 && stale.status < 500);
  const approved = await submit(reviewer, '通过材料审核', run + '/confirm');
  assert.equal(approved.data.status, 'submitted');
  assert.ok(approved.data.event_id);
  const replay = await appRequest(reviewer, run + '/confirm', approved.command);
  assert.deepEqual(replay.data, approved.data);
  assert.equal(replay.status, 200);
  await reviewer.getByText('当前没有待审核任务。').waitFor();
  await button(owner, '刷新进度').click();
  const [download] = await Promise.all([owner.waitForEvent('download'), button(owner, '下载 Word').click()]);
  assert.ok(download.suggestedFilename().endsWith('.docx'));
  const bytes = await readFile(await download.path());
  assert.equal(bytes.subarray(0, 2).toString(), 'PK');
  assert.deepEqual(errors, []);
  console.log('PASS · 画布配置、试运行、发布、补件、独立审核、重审及 Word 下载');
} finally {
  await browser.close();
}
