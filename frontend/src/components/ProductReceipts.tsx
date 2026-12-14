import { useEffect, useState } from 'react';
import { api } from '../api/client';
import { Empty, ErrorBox, Loading } from './States';
import { date, money, number } from '../utils/format';

type Receipt = {id:number; sale_date:string; document_number:string; client:string; department:string; total_amount:number};
type Result = {items:Receipt[]; total:number; page:number; pages:number};

export function ProductReceipts({ filters, close }: {filters:object; close:()=>void}) {
  const [page, setPage] = useState(1);
  const [data, setData] = useState<Result>();
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  useEffect(()=>{
    const abort = new AbortController();
    setLoading(true); setError('');
    api<Result>(`/reports/product-sales/receipts?page=${page}`, {
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(filters), signal:abort.signal,
    }).then(value=>{if(!abort.signal.aborted)setData(value)}).catch(e=>{if(!abort.signal.aborted)setError(e.message)}).finally(()=>{if(!abort.signal.aborted)setLoading(false)});
    return ()=>abort.abort();
  }, [filters, page]);
  return <><div className="backdrop" onClick={close}/><div className="report-modal" role="dialog" aria-modal="true" aria-label="Чеки с выбранными товарами">
    <div className="period-modal-head"><h2>Чеки с выбранными товарами</h2><button onClick={close}>Закрыть</button></div>
    <p>Чеки, содержащие хотя бы один выбранный товар. Каждый чек учитывается один раз.</p>
    {loading ? <Loading/> : error ? <ErrorBox text={error}/> : data && <><p>Количество чеков: <strong>{number(data.total)}</strong></p>{!data.items.length ? <Empty/> : <div className="table-wrap"><table><thead><tr>{['Дата','Документ','Клиент','Подразделение','Полная сумма чека'].map(label=><th key={label}>{label}</th>)}</tr></thead><tbody>{data.items.map(row=><tr key={row.id}><td>{date(row.sale_date)}</td><td>{row.document_number}</td><td>{row.client}</td><td>{row.department}</td><td>{money(row.total_amount)}</td></tr>)}</tbody></table></div>}</>}
    <div className="pagination"><button disabled={loading || page<=1} onClick={()=>setPage(page-1)}>Назад</button><span>{page} / {data?.pages || 1}</span><button disabled={loading || page>=(data?.pages || 1)} onClick={()=>setPage(page+1)}>Далее</button></div>
  </div></>;
}
