import { useProject } from '../../app/context.js';
import { ShellP } from '../../shell/Shell.jsx';
import { Empty } from '../../ui/index.jsx';
import PackFrame from '../../components/packs/PackFrame.jsx';
import PackCommandStatus, { usePackCommandStatus } from './PackCommandStatus.jsx';
import '../../styles/packs.css';

export default function PackPage({ route }) {
  const { extensions, meta } = useProject();
  const status = usePackCommandStatus(route.page);
  const definition = extensions?.pages?.find((item) => item.id === route.page && item.ui);
  return (
    <ShellP active={route.page}>
      <PackCommandStatus status={status} />
      {!extensions ? <div role="status">正在加载插件页面…</div> : !definition ? <Empty title="插件页面不可用" /> : (
        <PackFrame key={`${definition.pack}:${definition.ui.version}:${definition.ui.id}`} page
          editor={definition.ui} readonly={!!meta?.archived} onCommandChange={status.change} />
      )}
    </ShellP>
  );
}
