import { Button, ConfigProvider, Input, Modal, Select } from 'antd';
import { ACTIONS, toggleAction } from './access.js';
import { spaceLabel } from './management.js';
import Icon from './Icon.jsx';

export function Theme({ children }) {
  return (
    <ConfigProvider button={{ autoInsertSpace: false }} theme={{
      components: { Table: { headerBorderRadius: 0 }, Button: { primaryShadow: '0 1px 2px #08233519' } },
      token: {
        colorPrimary: '#007366', colorLink: '#007366', colorLinkHover: '#03594f',
        colorText: '#1c303a', colorTextSecondary: '#637580', colorBorder: '#d9e2e6',
        colorError: '#a94638', colorBgMask: '#14293359', controlHeight: 38, controlHeightLG: 43,
        fontFamily: 'system-ui, "PingFang SC", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif',
      },
    }}>{children}</ConfigProvider>
  );
}

export function Heading({ title, description, children }) {
  return (
    <div className="row heading">
      <div><h2>{title}</h2>{description && <p>{description}</p>}</div>
      {children && <div className="controls">{children}</div>}
    </div>
  );
}

export function Panel({ title, subtitle, count, tools, children, footer, className = '' }) {
  return (
    <section className={className ? 'panel ' + className : 'panel'}>
      {title && <div className="row panel-title">
        <div className="controls panel-heading">
          <div className="panel-title-main">
            <h3>{title}</h3>
            {subtitle && <div className="panel-subtitle">{subtitle}</div>}
          </div>
          {count != null && <span className="count">{count}</span>}
        </div>
        {tools && <div className="controls">{tools}</div>}
      </div>}
      {children}
      {footer && <div className="row panel-footer">{footer}</div>}
    </section>
  );
}

export function Editor({ title, onClose, onSave, saveText, busy, disabled, danger, children, width = 640, back }) {
  return (
    <Modal open centered width={width} className="editor" maskClosable={false}
      title={title} onCancel={onClose} keyboard={!busy} closable={!busy}
      footer={<>
        {back && <Button className="back" disabled={busy} onClick={back}>返回修改</Button>}
        <Button type="text" disabled={busy} onClick={onClose}>{onSave ? '取消' : '关闭'}</Button>
        {onSave && <Button type="primary" danger={danger} loading={busy} disabled={disabled}
          onClick={onSave}>{saveText}</Button>}
      </>}>
      {children}
    </Modal>
  );
}

export function Field({ label, id, tip, children }) {
  return (
    <div className="field">
      <label htmlFor={id}>{label}{tip && <span className="tip">{tip}</span>}</label>
      {children}
    </div>
  );
}

export function Choice({ title, detail, radio, checked, disabled, onChange }) {
  return (
    <label className="choice">
      <input type={radio ? 'radio' : 'checkbox'} name={radio} checked={checked} disabled={disabled}
        onChange={(e) => onChange(e.target.checked)} />
      <span><b>{title}</b>{detail && <small>{detail}</small>}</span>
    </label>
  );
}

export function ActionGrid({ value, onChange, allowed, busy, compact }) {
  return (
    <div className="choice-grid">
      {Object.entries(ACTIONS).map(([key, [title, detail]]) => {
        const blocked = allowed && !allowed.includes(key);
        return <Choice key={key} title={title} detail={blocked ? '组织已限制' : !compact && detail}
          checked={value.includes(key)} disabled={busy || blocked}
          onChange={(checked) => onChange(toggleAction(value, key, checked))} />;
      })}
    </div>
  );
}

export function Person({ label, type = 'user', color = 'green' }) {
  const icon = { group: 'UsersRound', all: 'Building2', space: 'FolderClosed' }[type];
  return (
    <div className="person">
      <span aria-hidden="true" className={'avatar ' + color + (type === 'space' ? ' square' : '')}>
        {icon ? <Icon name={icon} /> : Array.from(label)[0]?.toUpperCase()}
      </span><span>{label}</span>
    </div>
  );
}

export function Badge({ role, children }) {
  const color = !role ? 'green' : role.scope === 'tenant' ? 'green'
    : role.actions.includes('download') ? 'purple' : role.actions.includes('upload') ? 'sand' : 'blue';
  return (
    <span className={'badge role-badge ' + color}>
      <Icon name="ShieldCheck" size={13} />
      <span>{children}</span>
    </span>
  );
}

export function Search({ label, value, onChange }) {
  return <Input className="search" aria-label={label} placeholder={label} allowClear
    prefix={<Icon name="Search" size={16} />} value={value} onChange={(e) => onChange(e.target.value)} />;
}

export function SpacePicker({ spaces, space, names, onChange, busy, allowAll = false, multiple }) {
  const showBackend = spaces.some((s) => s.backend_id !== 'dap');
  const options = spaces.map((s) => ({ value: s.space_id, label: spaceLabel(s, names, showBackend) }));
  if (allowAll && spaces.length) options.unshift({ value: '', label: '全部知识空间' });
  return <Select size="large" className="space-picker" aria-label="切换知识空间" showSearch
    prefix={<Icon name="FolderClosed" />} optionFilterProp="label" disabled={busy || !spaces.length}
    mode={multiple ? 'multiple' : undefined} maxTagCount="responsive"
    value={multiple ?? space?.space_id ?? options[0]?.value} placeholder="暂无知识空间"
    onChange={onChange} options={options} />;
}
