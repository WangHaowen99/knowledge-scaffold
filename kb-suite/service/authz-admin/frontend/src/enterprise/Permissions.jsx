import { Alert, Button, Select, Spin } from 'antd';
import { useEffect, useState } from 'react';
import { candidates, errorText, isManagedBackend, requestManagement, spaceLabel } from './management.js';
import {
  ROLE_SCOPE, SOURCES, actionLabels, assignmentBody, assignmentTargets, libraryAssignments, otherActions, revokeShareBody,
} from './access.js';
import { Choice, Editor, Field, Person } from './Controls.jsx';
import Icon from './Icon.jsx';
import ResourceLabel from './ResourceLabel.jsx';

function Location({ names, space, library }) {
  return (
    <div className="location">
      <ResourceLabel type="tenant" className="location-item" iconSize={13}>{names.tenant}</ResourceLabel>
      <Icon name="ChevronRight" size={14} />
      <ResourceLabel type="space" className="location-item" iconSize={13}>{spaceLabel(space, names)}</ResourceLabel>
      <Icon name="ChevronRight" size={14} />
      <ResourceLabel type="library" className="location-item location-current" iconSize={13}>{names.kb(library.kb_id)}</ResourceLabel>
    </div>
  );
}

export function RevokeShare(props) {
  const { library, data, names, row, close, busy, change } = props;
  const other = otherActions(libraryAssignments(data, library), data.groups, row, row);
  const save = async () => {
    const body = revokeShareBody(library.kb_id, row);
    if (await change('revoke-share', body, '已收回对「' + names.subject(row) + '」的共享')) close();
  };
  return (
    <Editor title="收回共享" width={546} busy={busy} danger onClose={close} onSave={save} saveText="确认收回">
      <Location {...props} />
      <Person type={row.subject_type} label={names.subject(row)} />
      <p>确认收回 {names.user(row.actor_id)} 共享的「{row.role_name}」v{row.version}（{actionLabels(row.actions)}）？</p>
      {row.subject_type === 'group' && <div className="hint warn">该组及其子组的成员都会失去这条共享。</div>}
      {row.subject_type === 'all' && <div className="hint warn">组织全员都会失去这条共享。</div>}
      <div className="hint">
        {other.length > 0 && <>其他来源仍授予{actionLabels(other)}。</>}
        只收回这条共享，其他授权和文档例外仍然有效。所有者可按共享策略再次共享。
      </div>
    </Editor>
  );
}

export default function Permissions(props) {
  const { library, data, names, row, mode, close, busy, change } = props;
  const remove = mode === 'remove';
  const roles = data.roles.filter((r) => r.enabled && r.actions.length);
  const assignments = libraryAssignments(data, library);
  const targets = assignmentTargets(data, library, assignments, names);
  const [value, setValue] = useState();
  const [roleId, setRoleId] = useState(row?.role_id);
  const role = roles.find((r) => r.role_id === roleId);
  const target = row || targets.find((t) => t.value === value);
  const other = otherActions(assignments, data.groups, target, row);
  const title = remove ? '移除权限' : row ? '修改权限' : '分配权限';
  const save = async () => {
    const body = assignmentBody(library.kb_id, target, role, remove);
    const feedback = remove ? '已移除管理员分配的权限' : '已为' + names.subject(target) + '分配「' + role.name + '」';
    if (await change('assignment', body, feedback)) close();
  };
  const empty = !row && !targets.length ? '所有对象都已在名单中，可以直接修改已有授权。'
    : !remove && !roles.length ? '暂无已启用的知识角色，请联系组织知识管理员。' : '';
  return (
    <Editor {...{ title, busy }} width={remove ? 546 : 640} onClose={close} onSave={empty ? undefined : save}
      danger={remove} disabled={!target || (!remove && !role)} saveText={remove ? '确认移除' : row ? '保存修改' : '确认分配'}>
      <Location {...props} />
      {empty ? <div className="hint">{empty}</div> : <>
        {row ? <Person type={row.subject_type} label={names.subject(row)} /> : (
          <Field label="授权给" id="target">
            <Select id="target" size="large" showSearch optionFilterProp="label" placeholder="选择成员、授权组或组织全员"
              value={value} onChange={setValue} options={targets} disabled={busy} />
          </Field>
        )}
        {row && <p>{remove ? '确认移除管理员分配的' : '当前角色为'}「{row.role_name}」v{row.version}
          （{actionLabels(row.actions)}）{remove ? '？' : '。保存后使用所选角色的最新版本。'}</p>}
        {!remove && <Field label="选择知识角色">
          <div className="choice-grid">
            {roles.map((r) => <Choice key={r.role_id} radio="role" checked={r.role_id === roleId} disabled={busy}
              onChange={() => setRoleId(r.role_id)} title={r.name}
              detail={<>{actionLabels(r.actions)}<br />{ROLE_SCOPE[r.scope]} · v{r.version}</>} />)}
          </div>
        </Field>}
        {target?.subject_type === 'all' && <div className="hint warn">组织全员随有效成员动态变化，包含以后加入的成员。</div>}
        {(remove || other.length > 0) && <div className="hint">
          {other.length > 0 ? '其他来源仍授予' + actionLabels(other) + '。' : '其他独立授权和所有权会保留。'}
          {!remove && role && '分配后合计可' + actionLabels([...other, ...role.actions]) + '。'}
        </div>}
      </>}
    </Editor>
  );
}

function Paths({ paths, names, ownership }) {
  return paths.map((path, i) => (
    <small key={i}>{!ownership && path.length === 1 ? '直接授权 · ' : ''}
      {[...path.slice(0, -1), names.user(path.at(-1))].join(' → ')}</small>
  ));
}

function LookupResult({ result, data, names }) {
  const spaces = result.creatable_spaces.filter((item) =>
    data.spaces.some((s) => s.space_id === item.space_id && isManagedBackend(s.backend_id)));
  return (
    <>
      <div className={'hint ' + (result.owner || result.actions.length ? 'ok' : '')}>
        <b>{result.owner ? '所有者，可管理本库及全部内容' : result.actions.length
          ? actionLabels(result.actions) : '暂无本库权限'}</b>
        <small>仅展示整库权限，单独设置的访问例外仍然生效。</small>
      </div>
      {result.sources.length > 0 && <div>
        <b>权限来源</b>
        {result.sources.map((s, i) => (
          <div className="detail-line" key={i}>
            <div><b>{SOURCES[s.source]}</b>{s.source !== 'ownership' && <> · <ResourceLabel type="role" className="resource-compact" iconSize={12}>{s.role_name}</ResourceLabel> v{s.version}</>}
              <Paths paths={s.paths} names={names} ownership={s.source === 'ownership'} /></div>
            <span>{actionLabels(s.actions)}</span>
          </div>
        ))}
      </div>}
      <div>
        <b>可建库空间</b>
        {spaces.length ? spaces.map((s) => (
          <div key={s.space_id} className="detail-line">
            <div><ResourceLabel type="space" iconSize={13}>{spaceLabel(s, names)}</ResourceLabel><Paths paths={s.paths} names={names} /></div>
            <span className="badge green">可建库</span>
          </div>
        )) : <p className="muted">在当前管理范围内未获得建库授权。</p>}
      </div>
    </>
  );
}

export function Lookup(props) {
  const { close, library, data, denied } = props;
  const [user, setUser] = useState(props.initialUser);
  const [result, setResult] = useState();
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    if (!user) return;
    const controller = new AbortController();
    const { signal } = controller;
    const body = { tenant_id: data.tenant_id, kb_id: library.kb_id, user_id: user };
    requestManagement('lookup', body, signal).then((view) => {
      if (!signal.aborted) setResult(view);
    }).catch((ex) => {
      if (signal.aborted) return;
      if (ex.status === 401 || ex.status === 403) denied(ex);
      else setError(errorText(ex));
    });
    return () => controller.abort();
  }, [user, data.tenant_id, library.kb_id, retry, denied]);

  return (
    <Editor title="查个人权限" onClose={close}>
      <Location {...props} />
      {data.users.length ? <Field label="选择成员" id="person">
        <Select id="person" size="large" showSearch optionFilterProp="label" placeholder="搜索组织成员"
          value={user} options={candidates(data.users)} onChange={(id) => {
            setResult(undefined);
            setError('');
            setUser(id);
          }} />
      </Field> : <div className="hint">暂时没有可查询的已登记成员。</div>}
      {error ? <Alert type="error" showIcon message={error} action={<Button size="small"
        onClick={() => { setError(''); setRetry(retry + 1); }}>重试</Button>} />
        : result ? <LookupResult result={result} {...props} /> : user && <Spin />}
    </Editor>
  );
}
