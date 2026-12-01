import {act,cleanup,fireEvent,render,screen} from '@testing-library/react';
import {afterEach,expect,it,vi} from 'vitest';
import {AnalyticsPage} from '../src/pages/AnalyticsPage';
import {ApiError} from '../src/api/client';
import {retryBusyRequest} from '../src/api/retryBusyRequest';
vi.mock('../src/components/AnalyticsFilters',()=>({AnalyticsFilters:({value,onChange}:any)=><button onClick={()=>onChange({...value,period:'week',date_from:'2026-11-25',date_to:'2026-12-01'})}>Неделя</button>}));
vi.mock('recharts',()=>{const Box=({children}:any)=><div>{children}</div>;return {Bar:()=>null,BarChart:Box,CartesianGrid:()=>null,ResponsiveContainer:Box,Tooltip:()=>null,XAxis:()=>null,YAxis:()=>null};});
afterEach(()=>{cleanup();vi.useRealTimers();vi.unstubAllGlobals()});
const result=(data:unknown,status=200,headers?:HeadersInit)=>new Response(JSON.stringify(data),{status,headers});
const summary={current:{revenue:123,sales_count:1},changes:{}};
const graph={sections:[],items:[]};
const flush=()=>act(async()=>{await Promise.resolve()});
it('loads KPI before chart, including after filter changes',async()=>{
  const pending:Array<(response:Response)=>void>=[];
  const fetch=vi.fn((url:string)=>url.includes('/overview?')?new Promise<Response>(resolve=>pending.push(resolve)):Promise.resolve(result(graph)));
  vi.stubGlobal('fetch',fetch);render(<AnalyticsPage/>);
  expect(fetch.mock.calls).toHaveLength(1);
  expect(fetch.mock.calls[0][0]).toContain('/overview?');
  await act(async()=>pending[0](result(summary)));
  expect(fetch.mock.calls[1][0]).toContain('/dynamics?');
  fireEvent.click(screen.getByRole('button',{name:'Неделя'}));await flush();
  expect(fetch.mock.calls).toHaveLength(3);
  expect(fetch.mock.calls[2][0]).toContain('/overview?');
  await act(async()=>pending[1](result(summary)));
  expect(fetch.mock.calls).toHaveLength(4);
  expect(fetch.mock.calls[3][0]).toContain('/dynamics?group_by=day');
  expect(fetch.mock.calls[3][0]).toContain('date_from=2026-11-25');
});
it('recovers after Retry-After without starting chart early',async()=>{
  vi.useFakeTimers();let calls=0;
  const fetch=vi.fn(async(url:string)=>url.includes('/overview?')&&++calls===1?result({detail:'busy'},503,{'Retry-After':'10'}):result(url.includes('/overview?')?summary:graph));
  vi.stubGlobal('fetch',fetch);render(<AnalyticsPage/>);await flush();
  await act(async()=>vi.advanceTimersByTimeAsync(9999));expect(fetch).toHaveBeenCalledTimes(1);
  await act(async()=>vi.advanceTimersByTimeAsync(1));expect(fetch).toHaveBeenCalledTimes(3);
  expect(screen.getByText('Выручка')).toBeTruthy();
});
it('bounds retries and offers manual recovery',async()=>{
  vi.useFakeTimers();
  const fetch=vi.fn(async(_url:string)=>result({detail:'Товарная аналитика занята'},503,{'Retry-After':'10'}));
  vi.stubGlobal('fetch',fetch);render(<AnalyticsPage/>);await flush();
  await act(async()=>vi.advanceTimersByTimeAsync(30000));expect(fetch).toHaveBeenCalledTimes(4);
  expect(screen.getByText('Товарная аналитика занята')).toBeTruthy();
  fetch.mockImplementation(async(url:string)=>result(url.includes('/overview?')?summary:graph));
  fireEvent.click(screen.getByRole('button',{name:'Повторить загрузку'}));await flush();
  expect(screen.getByText('Выручка')).toBeTruthy();
});
it('cancels retries on filter change and unmount',async()=>{
  vi.useFakeTimers();const fetch=vi.fn(async()=>result({detail:'busy'},503,{'Retry-After':'10'}));
  vi.stubGlobal('fetch',fetch);const view=render(<AnalyticsPage/>);await flush();
  fireEvent.click(screen.getByRole('button',{name:'Неделя'}));await flush();expect(fetch).toHaveBeenCalledTimes(2);
  view.unmount();await act(async()=>vi.advanceTimersByTimeAsync(60000));expect(fetch).toHaveBeenCalledTimes(2);
});
it.each([400,401,403,422,500,502])('does not retry HTTP %i',async(status)=>{
  const error=new ApiError('failure',status,'10');const request=vi.fn().mockRejectedValue(error);
  await expect(retryBusyRequest(request,new AbortController().signal)).rejects.toBe(error);expect(request).toHaveBeenCalledTimes(1);
});
it('honors HTTP dates and leaves long waits manual',async()=>{
  vi.useFakeTimers();vi.setSystemTime(new Date('2026-12-01T10:00:00Z'));
  const request=vi.fn().mockRejectedValueOnce(new ApiError('busy',503,'Tue, 01 Dec 2026 10:00:30 GMT')).mockResolvedValue('ok');
  const promise=retryBusyRequest(request,new AbortController().signal);
  await vi.advanceTimersByTimeAsync(29999);expect(request).toHaveBeenCalledTimes(1);
  await vi.advanceTimersByTimeAsync(1);await expect(promise).resolves.toBe('ok');
  const long=vi.fn().mockRejectedValue(new ApiError('busy',503,'120'));
  await expect(retryBusyRequest(long,new AbortController().signal)).rejects.toThrow('busy');expect(long).toHaveBeenCalledTimes(1);
});
