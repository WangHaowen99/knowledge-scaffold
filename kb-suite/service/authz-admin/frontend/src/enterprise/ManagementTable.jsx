import { Grid, Table } from 'antd';

export default function ManagementTable({ columns, width, empty, pagination, ...props }) {
  const narrow = Grid.useBreakpoint().xs;
  const compact = {
    key: 'summary',
    render: (_, row) => (
      <dl className="row-summary">
        {columns.map(({ title, dataIndex, render }) => {
          const value = render ? render(row[dataIndex], row) : row[dataIndex];
          if (value == null || value === false) return null;
          return <div key={title}><dt>{title}</dt><dd>{value}</dd></div>;
        })}
      </dl>
    ),
  };
  return (
    <Table {...props} size="small" columns={narrow ? [compact] : columns} showHeader={!narrow}
      scroll={narrow ? undefined : { x: width }} pagination={{ hideOnSinglePage: true, ...pagination }}
      locale={{ emptyText: empty }} />
  );
}
