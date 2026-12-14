import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { Bar, BarChart, Line, LineChart, Tooltip, XAxis } from 'recharts';
import { SwitchableChart } from '../src/components/SwitchableChart';
import { ProductReceipts } from '../src/components/ProductReceipts';

vi.mock('recharts',()=>({
  ResponsiveContainer:({children}:any)=><div>{children}</div>,
  BarChart:({data,children}:any)=><div data-testid="bars" data-values={JSON.stringify(data)}>{children}</div>,
  LineChart:({data,children}:any)=><div data-testid="lines" data-values={JSON.stringify(data)}>{children}</div>,
  Bar:({dataKey,fill}:any)=><span data-testid="bar" data-color={fill}>{dataKey}</span>,
  Line:({dataKey,stroke}:any)=><span data-testid="line" data-color={stroke}>{dataKey}</span>,
  PieChart:()=>null,Pie:()=>null,YAxis:()=>null,
  XAxis:({dataKey}:any)=><span data-testid="axis">{dataKey}</span>,Tooltip:()=><span data-testid="tooltip"/>,
}));
afterEach(()=>{cleanup();vi.unstubAllGlobals()});

it('switches mapped series without losing data, colors, axes or tooltip',()=>{
  const data=[{period:'September',current:12,previous:7}];
  render(<SwitchableChart height={300}><BarChart data={data}><XAxis dataKey="period"/><Tooltip/>{['current','previous'].map(key=><Bar key={key} dataKey={key} fill="#123456"/>)}</BarChart></SwitchableChart>);
  fireEvent.click(screen.getByRole('button',{name:'График'}));
  expect(JSON.parse(screen.getByTestId('lines').getAttribute('data-values')!)).toEqual(data);
  expect(screen.getAllByTestId('line').map(x=>x.textContent)).toEqual(['current','previous']);
  expect(screen.getAllByTestId('line')[0].getAttribute('data-color')).toBe('#123456');
  expect(screen.getByTestId('axis').textContent).toBe('period');
  expect(screen.getByTestId('tooltip')).toBeTruthy();
  fireEvent.click(screen.getByRole('button',{name:'Столбчатая'}));
  expect(screen.getAllByTestId('bar')).toHaveLength(2);
});

it('switches a line comparison to bars and back',()=>{
  render(<SwitchableChart height={300}><LineChart data={[{current:12}]}><Line dataKey="current" stroke="#abcdef"/></LineChart></SwitchableChart>);
  fireEvent.click(screen.getByRole('button',{name:'Столбчатая'}));
  expect(screen.getByTestId('bar').getAttribute('data-color')).toBe('#abcdef');
  fireEvent.click(screen.getByRole('button',{name:'График'}));
  expect(screen.getByTestId('line').textContent).toBe('current');
});

it('paginates receipt list using the same report selection',async()=>{
  const filters={products:[{code:'001',name:'Product'}],date_from:'2026-09-01',date_to:'2026-09-30'};
  const fetch=vi.fn(async(url:string,_init?:RequestInit)=>new Response(JSON.stringify({total:51,pages:2,page:url.includes('page=2')?2:1,items:[{id:url.includes('page=2')?2:1,sale_date:'2026-09-01',document_number:url.includes('page=2')?'Second receipt':'First receipt',client:'Buyer',department:'Shop',total_amount:100}]})));
  vi.stubGlobal('fetch',fetch);
  render(<ProductReceipts filters={filters} close={()=>{}}/>);
  await screen.findByText('First receipt');
  fireEvent.click(screen.getByRole('button',{name:'Далее'}));
  await screen.findByText('Second receipt');
  expect(screen.queryByText('First receipt')).toBeNull();
  expect(screen.getByRole('button',{name:'Далее'}).hasAttribute('disabled')).toBe(true);
  expect(fetch).toHaveBeenCalledTimes(2);
  for(const call of fetch.mock.calls) expect(JSON.parse(call[1]!.body as string)).toEqual(filters);
});
