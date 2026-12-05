import { useEffect, useRef, useState } from 'react';
import { Box, Plug, RefreshCw, X } from 'lucide-react';
import { Act, Mini, api } from './shared.jsx';
import { encodeFields } from './workflowFields.mjs';
import { isTextModel } from './graph.mjs';
import { suggestedAlias } from './pluginCatalog.mjs';

function InstalledPlugin({ plugin, def, catalog, update, apiBase }) {
  const [alias, setAlias] = useState(() => suggestedAlias(def, catalog, plugin));
  const [busy, setBusy] = useState(false);
  const [connection, setConnection] = useState(null);
  const [editing, setEditing] = useState('');
  const setup = Object.entries(plugin.install_inputs || {});
  const needsModel = isTextModel(plugin) && !!plugin.install_inputs?.connection;
  useEffect(() => {
    if (!needsModel) return;
    const controller = new AbortController();
    api('/api/model', undefined, 'canvas', controller.signal)
      .then(info => setConnection(info.implementation_id)).catch(e => { if (!controller.signal.aborted) setError(e.message); });
    return () => controller.abort();
  }, [needsModel]);
  const [addingAlias, setAddingAlias] = useState(false);
  const [error, setError] = useState('');
  async function bind(e) {
    e.preventDefault();
    if (!alias.trim() || busy) return;
    setBusy(true);
    setError('');
    try {
      const values = new FormData(e.currentTarget);
      const configuration = {};
      for (const [name, field] of setup) {
        const value = values.get('config.' + name);
        if (field.type === 'file') {
          if (value?.name && !value.size) throw new Error((field.label || name) + ' 需要非空文件。');
          if (value?.size) Object.assign(configuration, await encodeFields(
            { [name]: { file_media: field.media_type || value.type } }, {}, { [name]: value }));
        } else if (typeof value === 'string' && value.length) configuration[name] = value;
      }
      const fresh = await api(apiBase + '/plugins/bind', { plugin_id: plugin.id, alias: alias.trim(), configuration });
      update(fresh);
      setAlias(suggestedAlias(def, fresh, plugin));
      setAddingAlias(false); setEditing('');
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="installed-plugin">
      <header>
        <Box size={19} />
        <strong>{plugin.name}</strong>
        <code>v{plugin.version}</code>
      </header>
      <code className="plugin-interface">{plugin.interface}</code>
      <dl>
        <dt>输入</dt>
        <dd>
          {Object.entries(plugin.inputs || {})
            .map(([name, type]) => name + ' · ' + type)
            .join('，') || (isTextModel(plugin) ? '由调用节点声明' : '无')}
        </dd>
        <dt>输出</dt>
        <dd>{isTextModel(plugin) ? '由调用节点声明' : plugin.output}</dd>
      </dl>
      {plugin.bindings.length > 0 && (
        <div className="plugin-bound">
          <Plug size={14} />
          已绑定 · {plugin.bindings.join('、')}
          {setup.length > 0 && plugin.bindings.map(name => <button key={name} type="button" className="text-link"
            onClick={() => { setAlias(name); setEditing(name); setAddingAlias(true); }}>
            配置 {name}{catalog.resources[name]?.configuration_revision ? ' · ' + String(catalog.resources[name].configuration_revision).slice(0, 8) : ''}
          </button>)}
          {!addingAlias && (
            <button
              className="text-link"
              onClick={() => {
                setEditing(''); setAddingAlias(true);
                setAlias(suggestedAlias(def, catalog, plugin));
              }}
            >
              添加别名
            </button>
          )}
        </div>
      )}
      {(!plugin.bindings.length || addingAlias) && (
        <form key={editing} onSubmit={bind}>
          <label className="field">
            资源别名
            <input
              aria-label={plugin.name + ' 资源别名'}
              readOnly={!!editing}
              value={alias}
              pattern="[A-Za-z_][A-Za-z0-9_]*"
              required
              onChange={(e) => setAlias(e.target.value)}
            />
          </label>
          {setup.map(([name, field]) =>
            <label className="field" key={name}>{field.label || name}
              {field.type === 'file'
                ? <input type="file" name={'config.' + name} accept={field.media_type} required={field.required}/>
                : needsModel && name === 'connection'
                  ? <select required name={'config.' + name} key={connection || ''} defaultValue={connection || ''}>
                      <option value="">请先配置工作空间文本模型</option>
                      {connection && <option value={connection}>{connection}</option>}
                    </select>
                  : <input type="text" name={'config.' + name} required={field.required} defaultValue={field.default ?? ''}/>}
            </label>)}
          <Act type="submit" disabled={busy || !alias.trim()}>
            {editing ? '保存配置版本' : '绑定到工作空间'}
          </Act>
        </form>
      )}
      {error && (
        <p className="inline-error" role="alert">
          {error}
        </p>
      )}
    </section>
  );
}

export default function WorkspacePlugins({ def, catalog, refresh, refreshing, update, close, apiBase = '/api' }) {
  const dialog = useRef(null);
  useEffect(() => {
    const el = dialog.current,
      opener = document.activeElement;
    el.showModal();
    return () => {
      el.close();
      opener?.focus?.();
    };
  }, []);
  return (
    <dialog
      ref={dialog}
      className="run-dialog plugins-dialog"
      aria-labelledby="workspace-plugins-title"
      onCancel={(e) => {
        e.preventDefault();
        close();
      }}
    >
      <header>
        <span className="run-header-icon">
          <Plug size={18} />
        </span>
        <div>
          <span className="micro">{catalog.workspace_id}</span>
          <h2 id="workspace-plugins-title">工作空间插件</h2>
        </div>
        <Mini label="关闭插件面板" onClick={close}>
          <X size={18} />
        </Mini>
      </header>
      <div className="dialog-content">
        <div className="plugins-heading">
          <h3>主机已安装 · {catalog.plugins.length}</h3>
          <Act onClick={refresh} disabled={refreshing}>
            <RefreshCw size={14} />
            刷新插件
          </Act>
        </div>
        {catalog.plugins.map((plugin) => (
          <InstalledPlugin
            key={plugin.id + '@' + plugin.version}
            plugin={plugin}
            apiBase={apiBase}
            catalog={catalog}
            def={def}
            update={update}
          />
        ))}
        {!catalog.plugins.length && (
          <p className="hint">主机还没有可用插件。安装插件包后刷新列表，即可绑定到此工作空间。</p>
        )}
      </div>
    </dialog>
  );
}
