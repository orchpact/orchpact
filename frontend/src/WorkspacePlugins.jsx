import { useEffect, useRef, useState } from 'react';
import { Box, Plug, RefreshCw, X } from 'lucide-react';
import { Act, Mini, api } from './shared.jsx';
import { suggestedAlias } from './pluginCatalog.mjs';

function InstalledPlugin({ plugin, def, catalog, update, apiBase }) {
  const [alias, setAlias] = useState(() => suggestedAlias(def, catalog, plugin));
  const [busy, setBusy] = useState(false);
  const [addingAlias, setAddingAlias] = useState(false);
  const [error, setError] = useState('');
  async function bind(e) {
    e.preventDefault();
    if (!alias.trim() || busy) return;
    setBusy(true);
    setError('');
    try {
      const fresh = await api(apiBase + '/plugins/bind', { plugin_id: plugin.id, alias: alias.trim() });
      update(fresh);
      setAlias(suggestedAlias(def, fresh, plugin));
      setAddingAlias(false);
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
          {Object.entries(plugin.inputs)
            .map(([name, type]) => name + ' · ' + type)
            .join('，') || '无'}
        </dd>
        <dt>输出</dt>
        <dd>{plugin.output}</dd>
      </dl>
      {plugin.bindings.length > 0 && (
        <div className="plugin-bound">
          <Plug size={14} />
          已绑定 · {plugin.bindings.join('、')}
          {!addingAlias && (
            <button
              className="text-link"
              onClick={() => {
                setAddingAlias(true);
                setAlias(suggestedAlias(def, catalog, plugin));
              }}
            >
              添加别名
            </button>
          )}
        </div>
      )}
      {(!plugin.bindings.length || addingAlias) && (
        <form onSubmit={bind}>
          <label className="field">
            资源别名
            <input
              aria-label={plugin.name + ' 资源别名'}
              value={alias}
              pattern="[A-Za-z_][A-Za-z0-9_]*"
              required
              onChange={(e) => setAlias(e.target.value)}
            />
          </label>
          <Act type="submit" disabled={busy || !alias.trim()}>
            绑定到工作空间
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
