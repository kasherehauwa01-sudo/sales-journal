import { Children, Fragment, cloneElement, isValidElement, useState, type ComponentProps, type ReactElement, type ReactNode } from 'react';
import { Bar, BarChart, Line, LineChart, Pie, PieChart, ResponsiveContainer, XAxis, YAxis } from 'recharts';

type ChartKind = 'bar' | 'line' | 'pie';

// Preserve axes, tooltips, data and series visibility when changing presentation.
export function SwitchableChart({ children, ...container }: ComponentProps<typeof ResponsiveContainer>) {
  const chart = children as ReactElement<any>;
  const original: ChartKind = chart.type === LineChart ? 'line' : chart.type === PieChart ? 'pie' : 'bar';
  const [selected, setSelected] = useState<ChartKind>(original);
  function series(nodes: ReactNode): ReactNode {
    return Children.map(nodes, node => {
      if (!isValidElement<any>(node)) return node;
      const element = node as ReactElement<any>;
      if (node.type === Fragment) return cloneElement(element, {}, series(element.props.children));
      if (node.type !== Bar && node.type !== Line) return node;
      const { fill, stroke, stackId, radius, ...props } = element.props;
      const color = node.type === Bar ? fill : stroke;
      return selected === 'bar'
        ? <Bar {...props} fill={color} stackId={stackId} radius={node.type === Bar ? radius : undefined} />
        : <Line {...props} stroke={color} fill={color} type="monotone" dot={false} />;
    });
  }
  let content = chart;
  if (selected !== original) {
    const Chart = selected === 'line' ? LineChart : BarChart;
    if (original === 'pie') {
      const pie = Children.toArray(chart.props.children).find(node => isValidElement(node) && node.type === Pie) as ReactElement<any> | undefined;
      const Series = selected === 'line' ? Line : Bar;
      content = <Chart data={pie?.props.data}><XAxis dataKey={pie?.props.nameKey}/><YAxis/>{Children.map(chart.props.children, node => isValidElement(node) && node.type === Pie ? null : node)}<Series dataKey={pie?.props.dataKey} name="Выручка" fill="#2878ff" stroke="#2878ff" isAnimationActive={false}/></Chart>;
    } else {
      content = <Chart {...chart.props}>{series(chart.props.children)}</Chart>;
    }
  }
  return <div className="switchable-chart" style={{width: '100%', minWidth: 0, height: typeof container.height === 'string' ? container.height : undefined}}>
    <div className="chart-granularity" role="group" aria-label="Тип диаграммы" data-pdf-exclude>
      <button type="button" aria-pressed={selected === 'bar'} className={selected === 'bar' ? 'active' : ''} onClick={()=>setSelected('bar')}>Столбчатая</button>
      <button type="button" aria-pressed={selected === 'line'} className={selected === 'line' ? 'active' : ''} onClick={()=>setSelected('line')}>График</button>
      {original === 'pie' && <button type="button" aria-pressed={selected === 'pie'} className={selected === 'pie' ? 'active' : ''} onClick={()=>setSelected('pie')}>Круговая</button>}
    </div>
    <div style={{height: container.height === '100%' ? 'calc(100% - 38px)' : container.height, minWidth: 0}}><ResponsiveContainer {...container} height="100%">{content}</ResponsiveContainer></div>
  </div>;
}
