import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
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

it('shows ten receipts, loads all pages in a dialog and opens the sale card',async()=>{
  const filters={products:[{code:'001',name:'Product'}],date_from:'2026-09-01',date_to:'2026-09-30'};
  const rows=Array.from({length:201},(_,i)=>({id:i+1,sale_date:'2026-09-01',document_number:'Receipt '+(i+1),client:'Buyer',department:'Shop',total_amount:100,selected_amount:({1:2000,2:3000,3:1999.99,4:3000.01,5:2500,6:0,201:2500} as Record<number,number>)[i+1]??50}));
  const fetch=vi.fn(async(url:string,_init?:RequestInit)=>{
    if(url.endsWith('/sales/201'))return new Response(JSON.stringify({...rows[200],items:[{id:1,name:'Selected product',quantity:'1',actual_price:'100'}],total_amount:'100',social:false}));
    const params=new URL(url,'http://test').searchParams;
    const size=Number(params.get('page_size')),page=Number(params.get('page')||1);
    return new Response(JSON.stringify({total:201,pages:Math.ceil(201/size),page,items:rows.slice((page-1)*size,page*size)}));
  });
  vi.stubGlobal('fetch',fetch);
  render(<ProductReceipts filters={filters}/>);
  await screen.findByText('Receipt 10');
  expect(screen.queryByText('Receipt 11')).toBeNull();
  expect(screen.getAllByRole('row')).toHaveLength(11);
  fireEvent.click(screen.getByRole('button',{name:'Показать еще'}));
  const dialog=await screen.findByRole('dialog',{name:'Все чеки с выбранными товарами'});
  const last=await within(dialog).findByRole('button',{name:'Receipt 201'});
  expect(within(dialog).getAllByRole('row')).toHaveLength(202);
  expect(within(dialog).getByRole('columnheader',{name:'Сумма в чеке по выбранному товару'})).toBeTruthy();
  fireEvent.change(within(dialog).getByLabelText('От, ₽'),{target:{value:'2000'}});
  fireEvent.change(within(dialog).getByLabelText('До, ₽'),{target:{value:'3000'}});
  expect(within(dialog).getAllByRole('row')).toHaveLength(5);
  for(const id of [1,2,5,201])expect(within(dialog).getByRole('button',{name:'Receipt '+id,exact:true})).toBeTruthy();
  for(const id of [3,4,6])expect(within(dialog).queryByRole('button',{name:'Receipt '+id,exact:true})).toBeNull();
  fireEvent.change(within(dialog).getByLabelText('От, ₽'),{target:{value:'4000'}});
  expect(within(dialog).getByRole('alert')).toBeTruthy();
  fireEvent.click(within(dialog).getByRole('button',{name:'Сбросить'}));
  expect(within(dialog).getAllByRole('row')).toHaveLength(202);
  fireEvent.change(within(dialog).getByLabelText('От, ₽'),{target:{value:'0'}});
  fireEvent.change(within(dialog).getByLabelText('До, ₽'),{target:{value:'0'}});
  expect(within(dialog).getAllByRole('row')).toHaveLength(2);
  expect(within(dialog).getByRole('button',{name:'Receipt 6',exact:true})).toBeTruthy();
  fireEvent.click(within(dialog).getByRole('button',{name:'Сбросить'}));

  fireEvent.click(within(dialog).getByRole('button',{name:'Receipt 201',exact:true}));
  expect(await screen.findByText('Selected product')).toBeTruthy();
  const card=screen.getByRole('dialog',{name:'Карточка продажи'});
  fireEvent.click(within(card).getByRole('button',{name:'Закрыть'}));
  expect(await screen.findByRole('dialog',{name:'Все чеки с выбранными товарами'})).toBeTruthy();
  const calls=fetch.mock.calls.filter(([url])=>url.includes('/receipts'));
  expect(calls).toHaveLength(3);
  for(const call of calls)expect(JSON.parse(call[1]!.body as string)).toEqual(filters);
});

it('does not offer show all for ten or fewer receipts',async()=>{
  vi.stubGlobal('fetch',vi.fn(async()=>new Response(JSON.stringify({total:0,pages:1,page:1,items:[]}))));
  render(<ProductReceipts filters={{}}/>);
  await screen.findByText('0');
  expect(screen.queryByRole('button',{name:'Показать еще'})).toBeNull();
});
