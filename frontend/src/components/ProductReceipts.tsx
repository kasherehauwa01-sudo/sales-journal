import { useEffect, useState } from 'react';
import { api } from '../api/client';
import { SaleDrawer } from './SaleDrawer';
import { Empty, ErrorBox, Loading } from './States';
import { date, money, number } from '../utils/format';
import type { Sale } from '../types';

type Receipt = {id:number; sale_date:string; document_number:string; client:string; department:string; total_amount:number; selected_amount:number|string};
type Result = {items:Receipt[]; total:number; page:number; pages:number};

function ReceiptTable({rows, open}:{rows:Receipt[]; open:(id:number)=>void}) {
  return <div className="table-wrap"><table><thead><tr>{['Дата','Документ','Клиент','Подразделение','Полная сумма чека','Сумма в чеке по выбранному товару'].map(label=><th key={label}>{label}</th>)}</tr></thead>
    <tbody>{rows.map(row=><tr key={row.id} onClick={()=>open(row.id)} style={{cursor:'pointer'}}>
      <td>{date(row.sale_date)}</td><td><button type="button" onClick={event=>{event.stopPropagation();open(row.id)}}>{row.document_number}</button></td>
      <td>{row.client}</td><td>{row.department}</td><td>{money(row.total_amount)}</td><td>{money(row.selected_amount)}</td>
    </tr>)}</tbody></table></div>;
}

export function ProductReceipts({ filters }: {filters:object}) {
  const body=JSON.stringify(filters);
  const [data,setData]=useState<Result>();
  const [error,setError]=useState('');
  const [loading,setLoading]=useState(true);
  const [allOpen,setAllOpen]=useState(false);
  const [allRows,setAllRows]=useState<Receipt[]>();
  const [allError,setAllError]=useState('');
  const [amountFrom,setAmountFrom]=useState('');
  const [amountTo,setAmountTo]=useState('');
  const [retry,setRetry]=useState(0);
  const [selectedId,setSelectedId]=useState<number>();
  const [sale,setSale]=useState<Sale>();
  const [saleError,setSaleError]=useState('');
  const [saleRetry,setSaleRetry]=useState(0);
  useEffect(()=>{
    const abort=new AbortController();
    setLoading(true);setError('');setData(undefined);setAllOpen(false);setSelectedId(undefined);setAmountFrom('');setAmountTo('');
    api<Result>('/reports/product-sales/receipts?page_size=10',{
      method:'POST',headers:{'Content-Type':'application/json'},body,signal:abort.signal,
    }).then(value=>{if(!abort.signal.aborted)setData(value)})
      .catch(e=>{if(!abort.signal.aborted)setError(e.message)})
      .finally(()=>{if(!abort.signal.aborted)setLoading(false)});
    return ()=>abort.abort();
  },[body]);
  useEffect(()=>{
    if(!allOpen)return;
    const abort=new AbortController();
    setAllRows(undefined);setAllError('');
    async function loadAll(){
      const rows=new Map<number,Receipt>();
      let page=1,pages=1;
      do {
        const result=await api<Result>('/reports/product-sales/receipts?page_size=200&page='+page,{
          method:'POST',headers:{'Content-Type':'application/json'},body,signal:abort.signal,
        });
        if(abort.signal.aborted)return;
        result.items.forEach(row=>rows.set(row.id,row));
        pages=result.pages;page++;
      } while(page<=pages);
      if(!abort.signal.aborted)setAllRows([...rows.values()]);
    }
    loadAll().catch(e=>{if(!abort.signal.aborted)setAllError(e.message)});
    return ()=>abort.abort();
  },[allOpen,body,retry]);
  useEffect(()=>{
    setSale(undefined);setSaleError('');
    if(selectedId===undefined)return;
    const abort=new AbortController();
    api<Sale>('/sales/'+selectedId,{signal:abort.signal})
      .then(value=>{if(!abort.signal.aborted)setSale(value)})
      .catch(e=>{if(!abort.signal.aborted)setSaleError(e.message)});
    return ()=>abort.abort();
  },[selectedId,saleRetry]);
  const lower=amountFrom.trim()===''?undefined:Number(amountFrom);
  const upper=amountTo.trim()===''?undefined:Number(amountTo);
  const invalidRange=(lower!==undefined&&!Number.isFinite(lower))||(upper!==undefined&&!Number.isFinite(upper))||(lower!==undefined&&upper!==undefined&&lower>upper);
  const visibleRows=invalidRange?[]:allRows?.filter(row=>{
    const amount=Number(row.selected_amount);
    return (lower===undefined||amount>=lower)&&(upper===undefined||amount<=upper);
  });
  return <>
    <section className="panel product-receipts">
      <h2>Чеки с выбранными товарами</h2>
      <p>Чеки, содержащие хотя бы один выбранный товар. Каждый чек учитывается один раз. Если выбрано несколько товаров, их суммы в чеке складываются.</p>
      {loading?<Loading/>:error?<ErrorBox text={error}/>:data&&<>
        <p>Количество чеков: <strong>{number(data.total)}</strong>{data.total>10&&<> · Показаны первые 10</>}</p>
        {data.items.length?<ReceiptTable rows={data.items} open={setSelectedId}/>:<Empty/>}
        {data.total>10&&<div className="actions" data-pdf-exclude><button onClick={()=>setAllOpen(true)}>Показать еще</button></div>}
      </>}
    </section>
    {allOpen&&selectedId===undefined&&<><div className="backdrop" onClick={()=>setAllOpen(false)}/><div className="report-modal" role="dialog" aria-modal="true" aria-label="Все чеки с выбранными товарами">
      <div className="period-modal-head"><h2>Чеки с выбранными товарами</h2><button onClick={()=>setAllOpen(false)}>Закрыть</button></div>
      <fieldset className="receipt-amount-filter">
        <legend>Сумма в чеке по выбранному товару</legend>
        <label>От, ₽<input type="number" step="0.01" inputMode="decimal" value={amountFrom} onChange={event=>setAmountFrom(event.target.value)} disabled={!allRows}/></label>
        <label>До, ₽<input type="number" step="0.01" inputMode="decimal" value={amountTo} onChange={event=>setAmountTo(event.target.value)} disabled={!allRows}/></label>
        <button type="button" onClick={()=>{setAmountFrom('');setAmountTo('')}} disabled={!amountFrom&&!amountTo}>Сбросить</button>
      </fieldset>
      {invalidRange&&<p role="alert">Сумма «от» не должна превышать сумму «до». Введите корректный диапазон.</p>}
      {allError?<><ErrorBox text={allError}/><button onClick={()=>setRetry(retry+1)}>Повторить</button></>:!visibleRows?<Loading/>:<><p>Количество чеков: <strong>{number(visibleRows.length)}</strong> из {number(allRows?.length || 0)}</p>{visibleRows.length?<ReceiptTable rows={visibleRows} open={setSelectedId}/>:!invalidRange&&<Empty text="В указанном диапазоне чеки не найдены"/>}</>}
    </div></>}
    {selectedId!==undefined&&<div className="receipt-sale" data-pdf-exclude>
      <div className="backdrop" onClick={()=>setSelectedId(undefined)}/>
      {sale?<SaleDrawer sale={sale} onClose={()=>setSelectedId(undefined)}/>:<div className="report-modal" role="dialog" aria-modal="true" aria-label="Карточка продажи">
        <button onClick={()=>setSelectedId(undefined)}>Закрыть</button>
        {saleError?<><ErrorBox text={saleError}/><button onClick={()=>setSaleRetry(saleRetry+1)}>Повторить</button></>:<Loading/>}
      </div>}
    </div>}
  </>;
}
