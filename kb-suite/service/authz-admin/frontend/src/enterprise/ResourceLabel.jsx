import Icon from './Icon.jsx';

const icons = {
  space: 'FolderClosed', library: 'BookOpen', group: 'UsersRound',
  all: 'Building2', tenant: 'Building2', role: 'ShieldCheck',
};

export default function ResourceLabel({ type, children, className = '', iconSize = 14 }) {
  return (
    <span className={'resource-label resource-' + type + ' ' + className}>
      <span className="resource-mark" aria-hidden="true"><Icon name={icons[type]} size={iconSize} /></span>
      <span className="resource-text">{children}</span>
    </span>
  );
}
