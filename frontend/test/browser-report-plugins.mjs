import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { chromium } from 'playwright';

const browser = await chromium.launch();
async function open() {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await context.newPage();
  page.setDefaultTimeout(10000);
  page.on('pageerror', error => { throw error; });
  return page;
}
const button = (scope, name) => scope.getByRole('button', { name, exact: true });
const textField = (scope, name) => scope.getByRole('textbox', { name, exact: true });
async function submit(page, scope, name, suffix) {
  const [r] = await Promise.all([page.waitForResponse(r =>
    r.request().method() === 'POST' && new URL(r.url()).pathname.endsWith(suffix)), button(scope, name).click()]);
  const data = await r.json();
  assert.equal(r.status(), 200, JSON.stringify(data));
  return data;
}

try {
  const author = await open(), user = await open();
  await author.goto(process.env.CANVAS_URL);
  await author.getByRole('heading', { name: '工作空间应用' }).waitFor();
  await button(author, '从文件导入').click();
  await author.getByLabel('工作流文件').setInputFiles(process.env.REPORT_PATH);
  await author.getByLabel('新应用标识').fill('browser-report');
  await button(author, '导入为新应用').click();
  await author.waitForURL(url => url.searchParams.get('app') === 'browser-report');
  const collect = author.locator('[data-node-id="collect"] .node-name');
  await collect.click();
  const channel = author.getByLabel('任务渠道', { exact: true });
  assert.equal(await channel.inputValue(), 'inbox');
  await channel.selectOption('');
  let saved = await submit(author, author, '保存草稿', '/draft');
  assert.equal(saved.revision, 2);
  await author.reload();
  await collect.click();
  assert.equal(await channel.inputValue(), '');
  await channel.selectOption('inbox');
  saved = await submit(author, author, '保存草稿', '/draft');
  assert.equal(saved.revision, 3);
  await button(author, '工作空间模型设置').click();
  await author.getByLabel('模型服务地址').fill(process.env.MODEL_URL);
  await author.getByLabel('模型名称').fill('offline');
  await submit(author, author, '保存配置', '/model');
  await button(author, '关闭模型设置').click();

  async function bind(iface, alias, configure) {
    const plugin = author.locator('.installed-plugin').filter({ has: author.getByText(iface, { exact: true }) });
    await plugin.getByRole('textbox', { name: /资源别名/ }).fill(alias);
    if (configure) await configure(plugin);
    await submit(author, plugin, '绑定到工作空间', '/plugins/bind');
  }
  await button(author, '工作空间插件').click();
  await bind('model.text.generate@1', 'writer', plugin =>
    plugin.locator('select[name="config.connection"] option').nth(1).waitFor({ state: 'attached' }));
  await bind('fields.rule.check@1', 'check', plugin => plugin.locator('input[name="config.field"]').fill('material'));
  await bind('human.task.open@1', 'inbox');
  await button(author, '关闭插件面板').click();
  await submit(author, author, '编译校验', '/compile');

  async function start(page, scope, format, material) {
    await textField(scope, '报告主题').fill('离线核验');
    await textField(scope, '参考材料').fill(material);
    await scope.getByLabel('交付格式', { exact: true }).selectOption(format);
    return submit(page, scope, '开始运行', '/runs');
  }
  await button(author, '试运行').click();
  let trial = author.getByRole('dialog', { name: '试运行' });
  await trial.getByLabel('交付格式', { exact: true }).selectOption('docx');
  await trial.getByText(/缺少资源绑定.*word/).waitFor();
  assert.equal(await button(trial, '开始运行').isDisabled(), true);
  const text = await start(author, trial, 'text', '文本路径');
  assert.equal(text.candidate.tag, 'text');
  await button(author, '关闭试运行').click();

  await button(author, '工作空间插件').click();
  await bind('document.word.template@1', 'word', plugin => plugin.locator('input[type=file]').setInputFiles(process.env.TEMPLATE_PATH));
  await button(author, '关闭插件面板').click();
  await button(author, '试运行').click();
  trial = author.getByRole('dialog', { name: '试运行' });
  const tried = await start(author, trial, 'docx', '');
  assert.equal(tried.candidate.source.value.issues[0].field, 'material');
  await button(author, '关闭试运行').click();
  await button(author, '发布试运行快照').click();
  const release = await submit(author, author, '确认发布此快照', '/publish');

  await user.goto(release.url);
  await user.getByRole('heading', { name: '报告助手' }).waitFor();
  const initial = await start(user, user, 'docx', '');
  assert.equal(initial.candidate.source.value.issues[0].field, 'material');
  await user.getByText('查看候选来源', { exact: true }).click();
  await user.locator('.workflow-source pre').getByText(/"issues"/).waitFor();
  await user.reload();
  await user.getByRole('heading', { name: '补交参考材料' }).waitFor();
  await textField(user, '补交材料').fill('本批里程碑完成。');
  const preview = await submit(user, user, '补交材料', '/actions');
  assert.equal(preview.candidate.tag, 'docx');
  await textField(user, '要求修改').fill('补充下一步安排。');
  const revision = await submit(user, user, '要求修改', '/actions');
  assert.notEqual(revision.binding.candidate_id, preview.binding.candidate_id);
  const stale = await user.context().newPage();
  await stale.goto(release.url + '?run=' + initial.run_id + '&wait=' + preview.binding.wait_id);
  await stale.getByRole('alert').getByText(/新的候选/).waitFor();
  assert.equal(await button(stale, '确认定稿').count(), 0);
  assert.equal(await button(stale, '开始运行').count(), 0);
  await stale.getByRole('link', { name: '打开当前运行' }).click();
  await button(stale, '确认定稿').waitFor();
  await stale.close();
  await user.reload();
  await user.getByLabel('主题', { exact: true }).selectOption('contrast');
  const delivery = await submit(user, user, '确认定稿', '/confirm');
  assert.equal(delivery.status, 'completed');
  assert.deepEqual(delivery.binding, revision.binding);
  const [download] = await Promise.all([user.waitForEvent('download'), button(user, '下载 Word').click()]);
  assert.deepEqual(await readFile(await download.path()), Buffer.from(revision.candidate.payload.data, 'base64'));
  await author.goto(process.env.CANVAS_URL);
  await textField(author, '应用名称').fill('来自工作流库的应用');
  await textField(author, '应用标识').fill('browser-library');
  await button(author, '创建空白应用').click();
  await author.waitForURL(url => url.searchParams.get('app') === 'browser-library');
  await button(author, '工作流库').click();
  const library = author.getByRole('dialog', { name: '工作流库' });
  assert.equal(await library.getByLabel('已安装的公开入口').inputValue(), JSON.stringify(['text-kit@1','copy']));
  await library.getByLabel('加入方式').selectOption('first');
  const resolved = await submit(author, library, '加入工作流', '/libraries/materialize');
  await author.locator('[data-node-id="call_library"]').waitFor();
  const compiled = await submit(author, author, '编译校验', '/compile');
  const selected = await author.request.get(new URL('/api/applications/browser-library/workflow', process.env.CANVAS_URL).href);
  const { definition } = await selected.json();
  assert.equal(definition.workflows['main@1'].nodes.call_library.CALL.target, resolved.target);
  assert.deepEqual(definition.workflows['main@1'].nodes.call_library.CALL.args, { text: '$in.text' });
  assert.ok(compiled.program_sha256);
  await button(author, '试运行').click();
  await textField(author, '输入文本').fill('来自工作空间版本库');
  const copy = await submit(author, author, '开始运行', '/runs');
  assert.equal(copy.result, '来自工作空间版本库');
  console.log('PASS · 发现固定库版本，选公开入口作为首个调用，保存后编译试运行');
  console.log('PASS · 空工作空间导入、四插件配置、可选 Word、补件、修订、重开待办及按确认稿下载');
} finally {
  await browser.close();
}
