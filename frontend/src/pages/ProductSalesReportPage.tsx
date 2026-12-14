import { ProductReceipts } from "../components/ProductReceipts";
import { SwitchableChart } from "../components/SwitchableChart";
import { PdfExportButton, usePdfData } from "../components/PdfExportButton";
import { assertSameSnapshot, assertVisibleRows, assertComplete } from "../services/reportPdf";
import { serializeReportSelection } from "../utils/reportFilters";
import { BrandFilter } from "../components/BrandFilter";
import {ReportActions,ReportEmpty} from '../components/ReportActions';
import {useExplicitReport,reportJson,reportDownload,ReportHttpError} from '../hooks/useExplicitReport';
import {Bar,BarChart,CartesianGrid,Tooltip,XAxis,YAxis} from 'recharts';
import {Download,FolderOpen,Plus,Save,Trash2,X} from 'lucide-react';import {useEffect,useMemo,useState} from 'react';
import {api,query} from '../api/client';import {CatalogTreeMultiSelect} from '../components/CatalogTreeMultiSelect';import {MultiSelect} from '../components/MultiSelect';import {Empty,ErrorBox,Loading} from '../components/States';import {PeriodPicker,type Period} from '../components/PeriodPicker';import {useApi} from '../hooks/useApi';import {date,money,number,percent} from '../utils/format';
type Product={key:string;article?:string;code?:string;name:string;image_url?:string|null};type ProductPage={items:Product[];total:number;page:number;pages:number};type Filters={period:Period;date_from:string;date_to:string;manager:string[];buyer_type:string[];brands:string[];departments:string[];compare:boolean;comparison_mode:'previous_period'|'previous_year';products:Product[]};type Report={total:number;summary:any;products:any[];dynamics:any[];managers:any[];departments:any[]};type SavedSet={id:number;name:string;products:Product[]};type CatalogFilterDef={key:string;label:string};
const iso=(d:Date)=>d.toISOString().slice(0,10);
function range(value:string){const now=new Date(),from=new Date(now),to=new Date(now);if(value==='yesterday'){from.setDate(from.getDate()-1);to.setDate(to.getDate()-1)}if(value==='week')from.setDate(from.getDate()-((from.getDay()+6)%7));if(value==='month')from.setDate(1);if(value==='previous'){from.setMonth(from.getMonth()-1,1);to.setDate(0)}return {date_from:iso(from),date_to:iso(to)}}
export function ProductSalesReportPage() {
  const initialPeriod = range("month");
  const [filters, setFilters] = useState<Filters>({
    period: "month",
    ...initialPeriod,
    manager: [],
    buyer_type: [],
    brands: [],
    departments: [],
    compare: false,
    comparison_mode: "previous_period",
    products: [],
  });
  const [receiptFilters, setReceiptFilters] = useState<object>();
  const [catalogPicker, setCatalogPicker] = useState(false);
  const [metric, setMetric] = useState<"revenue" | "units">("revenue");
  const [group, setGroup] = useState("day");
  const [topMetric, setTopMetric] = useState("revenue");
  const [topLimit, setTopLimit] = useState(10);
  const [baseDetails, setDetails] = useState<any>();
  const [detailProduct,setDetailProduct]=useState<any>();
  const [details,setPdfDetails]=usePdfData(baseDetails);
  const [selectedRows, setSelectedRows] = useState<Set<string>>(new Set());
  const [revision, setRevision] = useState(0);
  const { data: options } = useApi<{ departments: string[] }>("/filters");
  const { data: buyerTypes } = useApi<string[]>(
    "/integrations/clients-vr/buyer-types",
  );
  const { data: managers } = useApi<string[]>(
    "/integrations/clients-vr/managers",
  );
  const { data: sets } = useApi<SavedSet[]>(
    `/reports/product-sales/sets?revision=${revision}`,
  );
  const payload = (f: Filters) => ({
    date_from: f.date_from,
    date_to: f.date_to,
    manager: serializeReportSelection(f.manager),
    buyer_type: serializeReportSelection(f.buyer_type),
    brands: f.brands,
    departments: f.departments,
    compare: f.compare,
    comparison_mode: f.comparison_mode,
    products: f.products.map(({ article, code, name }) => ({
      article,
      code,
      name,
    })),
  });
  const controller = useExplicitReport(
    { filters, group },
    async (p, signal) => {
      setDetails(undefined);
      setReceiptFilters(undefined);
      if (!p.filters.products.length)
        throw new Error("Выберите хотя бы один товар");
      const init = {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload(p.filters)),
      };
      const summary = await reportJson<any>(
        "/reports/product-sales/summary",
        signal,
        init,
      );
      const products = await reportJson<any>(
        "/reports/product-sales/products?page_size=500",
        signal,
        init,
      );
      const dynamics = await reportJson<any[]>(
        `/reports/product-sales/dynamics?group_by=${p.group}`,
        signal,
        init,
      );
      let managerRows: any[] = [];
      try {
        managerRows = await reportJson<any[]>(
          "/reports/product-sales/managers",
          signal,
          init,
        );
      } catch (exc) {
        if (signal.aborted) throw exc;
        if (exc instanceof ReportHttpError && exc.status === 503)
          throw exc;
      }
      const departmentRows = await reportJson<any[]>(
        "/reports/product-sales/departments",
        signal,
        init,
      );
      const images = new Map(
        p.filters.products.map((item) => [item.key, item.image_url]),
      );
      return {
        summary,
        total: products.total,
        products: products.items.map((item: any) => ({
          ...item,
          image_url: images.get(item.key) || null,
        })),
        dynamics,
        managers: managerRows,
        departments: departmentRows,
      } as Report;
    },
  );
  const { data: baseReport, loading } = controller;
  const [report,setPdfData]=usePdfData(baseReport);
  async function preparePdf(signal:AbortSignal) {
    const init={method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload(controller.snapshot!.filters))};
    const summary=await reportJson<any>("/reports/product-sales/summary",signal,init);
    assertSameSnapshot(baseReport?.summary,summary);
    const full=await reportJson<any>("/reports/product-sales/products?full=true",signal,init);
    assertComplete(full.items,full.total);
    assertSameSnapshot(baseReport?.total,full.total);
    const images=new Map(controller.snapshot!.filters.products.map(item=>[item.key,item.image_url]));
    const products=full.items.map((item:any)=>({...item,image_url:images.get(item.key)||null}));
    assertVisibleRows(baseReport?.products||[],products,"key");
    if(baseDetails) {
      const fullDetails=await reportJson<any>("/reports/product-sales/details?full=true",signal,{...init,body:JSON.stringify({...payload(controller.snapshot!.filters),product:detailProduct})});
      assertComplete(fullDetails.items,fullDetails.total);
      assertSameSnapshot(baseDetails.total,fullDetails.total);
      assertVisibleRows(baseDetails.items,fullDetails.items,"id");
      setPdfDetails(fullDetails);
    }
    setPdfData({...baseReport!,products});
  }

  function add(products: Product[]) {
    const map = new Map(filters.products.map((x) => [x.key, x]));
    products.forEach((x) => map.set(x.key, x));
    setFilters({ ...filters, products: [...map.values()] });
  }
  async function saveSet() {
    const name = prompt("Название набора товаров");
    if (!name) return;
    try {
      await api("/reports/product-sales/sets", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name,
          products: filters.products.map(
            ({ article, code, name, image_url }) => ({
              article,
              code,
              name,
              image_url,
            }),
          ),
        }),
      });
      setRevision((x) => x + 1);
    } catch (e) {
      alert(e instanceof Error ? e.message : "Не удалось сохранить набор");
    }
  }
  async function renameSet(set: SavedSet) {
    const name = prompt("Новое название набора", set.name);
    if (!name) return;
    await api(`/reports/product-sales/sets/${set.id}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name,
        products: set.products.map(({ article, code, name, image_url }) => ({
          article,
          code,
          name,
          image_url,
        })),
      }),
    });
    setRevision((x) => x + 1);
  }
  async function deleteSet(set: SavedSet) {
    if (!confirm(`Удалить набор «${set.name}»?`)) return;
    await api(`/reports/product-sales/sets/${set.id}`, { method: "DELETE" });
    setRevision((x) => x + 1);
  }
  async function exportExcel() {
    if (controller.snapshot)
      await controller.perform("export", (signal) =>
        reportDownload(
          "/reports/product-sales/export",
          "Продажи по товарам.xlsx",
          signal,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload(controller.snapshot!.filters)),
          },
        ),
      );
  }
  async function openDetails(product: any) {
    if (controller.snapshot)
      await controller.perform(
        "details",
        (signal) =>
          reportJson<any>(
            `/reports/product-sales/details?${query({ page_size: 100 })}`,
            signal,
            {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                ...payload(controller.snapshot!.filters),
                product: {
                  article: product.article,
                  code: product.code,
                  name: product.name,
                },
              }),
            },
          ),
        value=>{setDetails(value);setDetailProduct({article:product.article,code:product.code,name:product.name})},
      );
  }
  const totals = report?.summary.current || {};
  const kpis = [
    ["Продажи, ₽", money(totals.revenue), "revenue"],
    ["Продано, шт.", number(totals.units), "units"],
    ["Количество чеков", number(totals.checks), "checks"],
    ["Уникальных клиентов", number(totals.clients), "clients"],
    ["Средняя цена продажи", money(totals.average_price), "average_price"],
    ["Единиц в чеке", number(totals.items_per_check), "items_per_check"],
    ["Сумма скидки, ₽", money(totals.discount_amount), "discount_amount"],
    ["Средний % скидки", percent(totals.average_discount), "average_discount"],
  ];
  const top = useMemo(
    () =>
      [...(baseReport?.products || [])]
        .sort((a, b) => b[topMetric] - a[topMetric])
        .slice(0, topLimit),
    [baseReport, topMetric, topLimit],
  );
  return (
    <div className="page product-report">
      <div className="page-title">
        <PdfExportButton report="product-sales" snapshot={controller.snapshot} disabled={controller.busy || controller.dirty} prepare={preparePdf} restore={()=>{setPdfData(undefined);setPdfDetails(undefined)}}/>
        <div>
          <h1>Продажи по товарам</h1>
          <p>Отчеты · Продажи по товарам</p>
        </div>
      </div>
      <section className="panel report-builder">
        <div className="actions">
          <button className="primary" onClick={() => setCatalogPicker(true)}>
            <Plus size={17} />
            Выбрать товары
          </button>
        </div>
        <div className="report-filters">
          <div className="report-period">
            <span>Период</span>
            <PeriodPicker
              showDay={false}
              showAll={false}
              value={filters}
              onChange={(period) => setFilters({ ...filters, ...period })}
            />
          </div>
          <BrandFilter value={filters.brands} onChange={brands => setFilters({ ...filters, brands })} />
          <label>
            Менеджер
            <MultiSelect options={managers || []} value={filters.manager} onChange={value => setFilters({ ...filters, manager: value })} searchable showActions />
          </label>
          <label>
            Вид покупателя
            <MultiSelect options={buyerTypes || []} value={filters.buyer_type} onChange={value => setFilters({ ...filters, buyer_type: value })} searchable showActions />
          </label>
          <label>
            Подразделения
            <MultiSelect
              options={options?.departments || []}
              value={filters.departments}
              onChange={(departments) =>
                setFilters({ ...filters, departments })
              }
            />
          </label>
          <label className="report-check">
            <input
              type="checkbox"
              checked={filters.compare}
              onChange={(e) =>
                setFilters({ ...filters, compare: e.target.checked })
              }
            />
            Сравнить с предыдущим периодом
          </label>
          <div className="comparison-selector">
            <button
              disabled={!filters.compare}
              className={
                filters.compare && filters.comparison_mode === "previous_year"
                  ? "active"
                  : ""
              }
              onClick={() =>
                setFilters({ ...filters, comparison_mode: "previous_year" })
              }
            >
              Год
            </button>
            <button
              disabled={!filters.compare}
              className={
                filters.compare && filters.comparison_mode === "previous_period"
                  ? "active"
                  : ""
              }
              onClick={() =>
                setFilters({ ...filters, comparison_mode: "previous_period" })
              }
            >
              Предыдущий период
            </button>
          </div>
        </div>
        <div className="report-selected-head">
          <b>Выбрано товаров: {filters.products.length}</b>
          <div className="actions">
            <button onClick={saveSet}>
              <Save size={16} />
              Сохранить набор
            </button>
            <button
              disabled={controller.busy || !controller.snapshot}
              onClick={exportExcel}
            >
              <Download size={16} />
              Выгрузить Excel
            </button>
          </div>
        </div>
        {sets?.length ? (
          <div className="saved-sets">
            <span>Сохраненные наборы:</span>
            {sets.map((set) => (
              <span className="saved-set" key={set.id}>
                <button onClick={() => add(set.products)}>
                  <FolderOpen size={14} />
                  {set.name}
                </button>
                <button title="Переименовать" onClick={() => renameSet(set)}>
                  ✎
                </button>
                <button title="Удалить" onClick={() => deleteSet(set)}>
                  ×
                </button>
              </span>
            ))}
          </div>
        ) : null}
        <div className="selected-products">
          {filters.products.map((x) => (
            <span key={x.key}>
              {x.name}
              <button
                onClick={() =>
                  setFilters({
                    ...filters,
                    products: filters.products.filter((p) => p.key !== x.key),
                  })
                }
              >
                <X size={13} />
              </button>
            </span>
          ))}
        </div>
        {filters.products.length > 0 && (
          <div className="actions">
            <button
              onClick={() =>
                setFilters({
                  ...filters,
                  products: filters.products.filter(
                    (x) => !selectedRows.has(x.key),
                  ),
                })
              }
              disabled={!selectedRows.size}
            >
              Удалить отмеченные
            </button>
            <button onClick={() => setFilters({ ...filters, products: [] })}>
              <Trash2 size={15} />
              Очистить список
            </button>
          </div>
        )}
        <ReportActions report={controller} />
      </section>
      <ReportEmpty show={!report && !loading} />{" "}
      {loading ? (
        <Loading />
      ) : (
        report && (
          <>
            <div className="kpis">
              {kpis.map(([label, value, key]) => {
                const change = report.summary.changes?.[key];
                return (
                  <div className="kpi" key={key}>
                    <span>{label}</span>
                    <strong>{value}</strong>
                    {key === "checks" && <button disabled={controller.busy || controller.dirty} onClick={()=>setReceiptFilters(payload(controller.snapshot!.filters))}>Показать чеки</button>}
                    {change && (
                      <small>
                        {change.absolute >= 0 ? "+" : ""}
                        {key === "revenue" || key === "discount_amount"
                          ? money(change.absolute)
                          : number(change.absolute)}{" "}
                        ·{" "}
                        {change.percent == null ? "—" : percent(change.percent)}
                      </small>
                    )}
                  </div>
                );
              })}
            </div>
            <ReportTable
              rows={report.products}
              compare={controller.snapshot?.filters.compare || false}
              selected={selectedRows}
              setSelected={setSelectedRows}
              openDetails={openDetails}
            />
            <section className="panel chart">
              <div className="section-title">
                <h2>Динамика продаж</h2>
                <div className="metric-toggle">
                  <button
                    className={metric === "revenue" ? "active" : ""}
                    onClick={() => setMetric("revenue")}
                  >
                    ₽
                  </button>
                  <button
                    className={metric === "units" ? "active" : ""}
                    onClick={() => setMetric("units")}
                  >
                    шт.
                  </button>
                </div>
                <div className="chart-granularity">
                  {[
                    ["day", "День"],
                    ["week", "Неделя"],
                    ["month", "Месяц"],
                  ].map((x) => (
                    <button
                      className={group === x[0] ? "active" : ""}
                      onClick={() => setGroup(x[0])}
                      key={x[0]}
                    >
                      {x[1]}
                    </button>
                  ))}
                </div>
              </div>
              <SwitchableChart height={300} width="100%">
                <BarChart data={report.dynamics}>
                  <CartesianGrid strokeDasharray="3 3" />
                  <XAxis dataKey="period" tickFormatter={date} />
                  <YAxis tickFormatter={number} />
                  <Tooltip
                    formatter={(v) =>
                      metric === "revenue"
                        ? money(Number(v))
                        : number(Number(v))
                    }
                  />
                  <Bar isAnimationActive={false} dataKey={metric} fill="#2878ff" />
                </BarChart>
              </SwitchableChart>
            </section>
            <section className="panel chart">
              <div className="section-title">
                <h2>ТОП товаров</h2>
                <div className="chart-granularity">
                  {[
                    ["revenue", "По выручке"],
                    ["units", "По количеству"],
                    ["checks", "По количеству чеков"],
                  ].map((x) => (
                    <button
                      className={topMetric === x[0] ? "active" : ""}
                      onClick={() => setTopMetric(x[0])}
                      key={x[0]}
                    >
                      {x[1]}
                    </button>
                  ))}
                  <button
                    onClick={() => setTopLimit(topLimit === 10 ? 20 : 10)}
                  >
                    ТОП-{topLimit}
                  </button>
                </div>
              </div>
              <SwitchableChart width="100%" height={320}><BarChart data={top}><CartesianGrid strokeDasharray="3 3"/><XAxis dataKey="name"/><YAxis tickFormatter={number}/><Tooltip formatter={value=>topMetric==='revenue'?money(Number(value)):number(Number(value))}/><Bar dataKey={topMetric} name={topMetric==='revenue'?'Продажи':topMetric==='units'?'Продано':'Чеков'} fill="#2878ff"/></BarChart></SwitchableChart>
            </section>
            <SimpleTable title="Продажи по менеджерам" rows={report.managers} />
            <SimpleTable
              title="Продажи по подразделениям"
              rows={report.departments}
            />
          </>
        )
      )}
      {receiptFilters && <ProductReceipts filters={receiptFilters} close={()=>setReceiptFilters(undefined)}/>}
      {catalogPicker && (
        <CatalogPicker
          current={filters.products}
          close={() => setCatalogPicker(false)}
          add={(items) => {
            add(items);
            setCatalogPicker(false);
          }}
        />
      )}
      {details && !loading && (
        <Details data={details} close={() => setDetails(undefined)} pdfAction={<PdfExportButton report="product-sales" snapshot={controller.snapshot} disabled={controller.busy || controller.dirty} prepare={preparePdf} restore={()=>{setPdfData(undefined);setPdfDetails(undefined)}}/>} />
      )}
    </div>
  );
}

function normalizeText(value:unknown){return String(value??'').trim().toLowerCase()}
function catalogProduct(item:any):Product{const code=String(item.code??item.product_code??'').trim()||undefined,article=String(item.article??item.sku??'').trim()||undefined,name=String(item.name??item.title??'Без названия');return {key:code?`code:${normalizeText(code)}`:article?`article:${normalizeText(article)}`:`name:${normalizeText(name)}`,code,article,name,image_url:item.image_url??null}}
function catalogItems(payload:any):any[]{if(Array.isArray(payload))return payload;for(const key of ['items','products','results','options'])if(Array.isArray(payload?.[key]))return payload[key];if(payload?.data)return catalogItems(payload.data);return []}
function catalogMeta(payload:any,items:number){const source=payload?.pagination||payload?.data?.pagination||payload?.data||payload||{};const total=Number(source.total??items),page=Number(source.page??1),pageSize=Number(source.page_size??50),pages=Number(source.pages??source.total_pages??Math.max(1,Math.ceil(total/pageSize)));return {total,page,pages}}
function filterDefinitions(payload:any):CatalogFilterDef[]{const source=Array.isArray(payload)?payload:Array.isArray(payload?.filters)?payload.filters:Array.isArray(payload?.items)?payload.items:Array.isArray(payload?.data)?payload.data:[];return source.map((item:any)=>typeof item==='string'?{key:item,label:item}:{key:String(item.key??item.id??item.code??item.name),label:String(item.label??item.title??item.name??item.key)}).filter((item:CatalogFilterDef)=>item.key)}
function ProductImage({src,name}:{src?:string|null;name:string}){const [failed,setFailed]=useState(false);useEffect(()=>setFailed(false),[src]);return src&&!failed?<img className="product-photo" src={src} alt={name} loading="lazy" onError={()=>setFailed(true)}/>:<span className="photo-placeholder">Нет фото</span>}

function CatalogPicker({current,close,add}:{current:Product[];close:()=>void;add:(x:Product[])=>void}){const {data:filterPayload,loading:filtersLoading,error:filtersError}=useApi<any>('/reports/product-sales/catalog/filters');const definitions=filterDefinitions(filterPayload);const [filters,setFilters]=useState<Record<string,string[]>>({});const [identifiers,setIdentifiers]=useState('');const [identifierQuery,setIdentifierQuery]=useState('');useEffect(()=>{const timer=setTimeout(()=>{setIdentifierQuery(identifiers);setPage(1)},400);return()=>clearTimeout(timer)},[identifiers]);const [search,setSearch]=useState('');const [debounced,setDebounced]=useState('');const [page,setPage]=useState(1);const [data,setData]=useState<ProductPage>();const [loading,setLoading]=useState(true);const [error,setError]=useState('');const [selected,setSelected]=useState<Map<string,Product>>(()=>new Map(current.map(x=>[x.key,x])));const [addingAll,setAddingAll]=useState(false);useEffect(()=>{const timer=setTimeout(()=>{setDebounced(search);setPage(1)},400);return()=>clearTimeout(timer)},[search]);useEffect(()=>{let active=true;setLoading(true);setError('');api<any>('/reports/product-sales/catalog/products/search',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({filters,identifiers:identifierQuery,search:debounced,page,page_size:50})}).then(payload=>{if(!active)return;const items=catalogItems(payload).map(catalogProduct),meta=catalogMeta(payload,items.length);setData({items,...meta})}).catch(e=>active&&setError(e instanceof Error?e.message:'Не удалось получить товары из CatalogVR')).finally(()=>active&&setLoading(false));return()=>{active=false}},[filters,identifierQuery,debounced,page]);const pageSelected=!!data?.items.length&&data.items.every(item=>selected.has(item.key));function toggle(item:Product){setSelected(old=>{const next=new Map(old);next.has(item.key)?next.delete(item.key):next.set(item.key,item);return next})}async function addAll(){setAddingAll(true);setError('');try{const found=new Map<string,Product>();let currentPage=1,total=Infinity;while(found.size<total){const payload=await api<any>('/reports/product-sales/catalog/products/search',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({filters,identifiers:identifierQuery,search:debounced,page:currentPage,page_size:500})});const items=catalogItems(payload).map(catalogProduct),meta=catalogMeta(payload,items.length);items.forEach(item=>found.set(item.key,item));total=meta.total;if(!items.length||currentPage>=meta.pages||items.length<500)break;currentPage++}setSelected(old=>new Map([...old,...found]))}catch(e){setError(e instanceof Error?e.message:'Не удалось добавить найденные товары')}finally{setAddingAll(false)}}return <><div className="backdrop" onClick={close}/><div className="report-modal catalog-picker"><div className="period-modal-head"><div><h2>Подобрать товары по фильтрам CatalogVR</h2><p>Найдено: {data?.total||0} · выбрано: {selected.size}</p></div><button onClick={close}><X/></button></div><div className="catalog-picker-grid"><aside className="catalog-filters"><h3>Фильтры</h3>{filtersLoading?<Loading/>:filtersError?<ErrorBox text={filtersError}/>:definitions.map(def=>/раздел|section/i.test(def.label)?<CatalogTreeMultiSelect key={def.key} label={def.label} value={filters[def.key]||[]} onChange={value=>{setFilters(old=>({...old,[def.key]:value}));setPage(1)}}/>:<CatalogFilter key={def.key} definition={def} value={filters[def.key]||[]} onChange={value=>{setFilters(old=>({...old,[def.key]:value}));setPage(1)}}/>)}</aside><section className="catalog-results"><label>Код / артикул<input className="report-search" placeholder="Коды или артикулы через пробел или запятую" value={identifiers} onChange={e=>{setIdentifiers(e.target.value);setPage(1)}}/></label><input className="report-search" placeholder="Артикул, код или наименование" value={search} onChange={e=>setSearch(e.target.value)}/>{loading?<Loading/>:error?<ErrorBox text={error}/>:!data?.items.length?<Empty/>:<div className="table-wrap"><table><thead><tr><th><input aria-label="Выбрать текущую страницу" type="checkbox" checked={pageSelected} onChange={()=>setSelected(old=>{const next=new Map(old);data.items.forEach(item=>pageSelected?next.delete(item.key):next.set(item.key,item));return next})}/></th><th>Фото</th><th>Артикул</th><th>Код</th><th>Наименование</th></tr></thead><tbody>{data.items.map(item=><tr key={item.key}><td><input type="checkbox" checked={selected.has(item.key)} onChange={()=>toggle(item)}/></td><td><ProductImage src={item.image_url} name={item.name}/></td><td>{item.article||'—'}</td><td>{item.code||'—'}</td><td>{item.name}</td></tr>)}</tbody></table></div>}<div className="pagination"><button disabled={page<=1} onClick={()=>setPage(page-1)}>Назад</button><span>{page} / {data?.pages||1}</span><button disabled={page>=(data?.pages||1)} onClick={()=>setPage(page+1)}>Далее</button></div></section></div><div className="catalog-picker-actions"><button onClick={close}>Отмена</button><button disabled={addingAll||!data?.total} onClick={addAll}>{addingAll?'Добавляем…':`Добавить все найденные (${data?.total||0})`}</button><button className="primary" disabled={!selected.size} onClick={()=>add([...selected.values()])}>Добавить выбранные ({selected.size})</button></div></div></>}
function CatalogFilter({definition,value,onChange}:{definition:CatalogFilterDef;value:string[];onChange:(x:string[])=>void}){const [open,setOpen]=useState(false);const [search,setSearch]=useState('');const [page,setPage]=useState(1);const {data,loading,error}=useApi<any>(open?`/reports/product-sales/catalog/filters/${encodeURIComponent(definition.key)}/options?${query({search,page,page_size:100})}`:'');const raw=catalogItems(data);const options=raw.map((item:any)=>typeof item==='string'?item:String(item.value??item.label??item.name??item.id));const meta=catalogMeta(data,options.length);return <div className="catalog-filter"><button className="catalog-filter-title" onClick={()=>setOpen(!open)}><span>{definition.label}</span><b>{value.length||''}</b></button>{open&&<div className="catalog-filter-options"><input placeholder="Поиск значения" value={search} onChange={e=>{setSearch(e.target.value);setPage(1)}}/>{loading?<span>Загрузка…</span>:error?<small className="filter-error">{error}</small>:options.map(option=><label key={option}><input type="checkbox" checked={value.includes(option)} onChange={()=>onChange(value.includes(option)?value.filter(x=>x!==option):[...value,option])}/>{option}</label>)}{meta.pages>1&&<div className="pagination"><button disabled={page<=1} onClick={()=>setPage(page-1)}>‹</button><span>{page}/{meta.pages}</span><button disabled={page>=meta.pages} onClick={()=>setPage(page+1)}>›</button></div>}</div>}</div>}

function ProductPicker({current,close,add}:{current:Product[];close:()=>void;add:(x:Product[])=>void}){const [search,setSearch]=useState('');const [page,setPage]=useState(1);const [selected,setSelected]=useState<Map<string,Product>>(()=>new Map(current.map(x=>[x.key,x])));const {data,loading,error}=useApi<ProductPage>(`/reports/product-sales/products/search?${query({search,page,page_size:50})}`);const pageSelected=data?.items.every(x=>selected.has(x.key))||false;function toggle(x:Product){setSelected(old=>{const next=new Map(old);next.has(x.key)?next.delete(x.key):next.set(x.key,x);return next})}return <><div className="backdrop" onClick={close}/><div className="report-modal"><div className="period-modal-head"><div><h2>Выбрать товары</h2><p>Выбрано: {selected.size}</p></div><button onClick={close}><X/></button></div><input className="report-search" placeholder="Артикул, код или наименование" value={search} onChange={e=>{setSearch(e.target.value);setPage(1)}}/>{loading?<Loading/>:error?<ErrorBox text={error}/>:<div className="table-wrap"><table><thead><tr><th><input type="checkbox" checked={pageSelected} onChange={()=>setSelected(old=>{const next=new Map(old);data?.items.forEach(x=>pageSelected?next.delete(x.key):next.set(x.key,x));return next})}/></th><th>Артикул</th><th>Код</th><th>Наименование</th></tr></thead><tbody>{data?.items.map(x=><tr key={x.key}><td><input type="checkbox" checked={selected.has(x.key)} onChange={()=>toggle(x)}/></td><td>{x.article||'—'}</td><td>{x.code||'—'}</td><td>{x.name}</td></tr>)}</tbody></table></div>}<div className="pagination"><button disabled={page<=1} onClick={()=>setPage(page-1)}>Назад</button><span>{page} / {data?.pages||1}</span><button disabled={page>=(data?.pages||1)} onClick={()=>setPage(page+1)}>Далее</button></div><div className="actions"><button onClick={close}>Отмена</button><button className="primary" onClick={()=>add([...selected.values()])}>Добавить в отчет ({selected.size})</button></div></div></>}
function ReportTable({rows,compare,selected,setSelected,openDetails}:{rows:any[];compare:boolean;selected:Set<string>;setSelected:(x:Set<string>)=>void;openDetails:(x:any)=>void}){const [sort,setSort]=useState('revenue');const [desc,setDesc]=useState(true);const sorted=[...rows].sort((a,b)=>{const left=a[sort]??'',right=b[sort]??'';return (left>right?1:left<right?-1:0)*(desc?-1:1)});const columns=[['article','Артикул'],['code','Код'],['name','Наименование'],['units','Продано, шт.'],...(compare?[['previous_units','Предыдущий период, шт.'],['units_change_percent','Изменение, %']]:[]),['revenue','Продажи, ₽'],...(compare?[['previous_revenue','Предыдущий период, ₽'],['revenue_change_percent','Изменение, %']]:[]),['checks','Чеков'],['clients','Клиентов'],['average_price','Средняя цена'],['discount_amount','Скидка, ₽'],['average_discount','Средний % скидки'],['last_sale','Последняя продажа'],['revenue_share','Доля в выручке']];function sortBy(key:string){if(!['units','revenue','checks','clients','average_price','discount_amount','last_sale'].includes(key))return;setDesc(sort===key?!desc:true);setSort(key)}function value(row:any,key:string){if(['units','previous_units'].includes(key))return number(row[key]);if(['revenue','previous_revenue','average_price','discount_amount'].includes(key))return money(row[key]);if(['units_change_percent','revenue_change_percent','average_discount','revenue_share'].includes(key))return row[key]==null?'—':percent(row[key]);if(key==='last_sale')return date(row[key]);return row[key]||'—'}return <section className="panel"><h2>Товары</h2>{!rows.length?<Empty/>:<div className="table-wrap product-report-table"><table><thead><tr><th></th>{columns.map(([key,label])=><th key={key} onClick={()=>sortBy(key)}>{label}{sort===key?(desc?' ↓':' ↑'):''}</th>)}</tr></thead><tbody>{sorted.map(x=><tr key={x.key} onClick={()=>openDetails(x)}><td onClick={e=>e.stopPropagation()}><input type="checkbox" checked={selected.has(x.key)} onChange={()=>{const next=new Set(selected);next.has(x.key)?next.delete(x.key):next.add(x.key);setSelected(next)}}/></td>{columns.map(([key])=><td key={key}>{value(x,key)}</td>)}</tr>)}<tr><th>Итого</th>{columns.map(([key])=><th key={key}>{key==='units'?number(rows.reduce((a,x)=>a+x.units,0)):key==='previous_units'?number(rows.reduce((a,x)=>a+x.previous_units,0)):key==='revenue'?money(rows.reduce((a,x)=>a+x.revenue,0)):key==='previous_revenue'?money(rows.reduce((a,x)=>a+x.previous_revenue,0)):''}</th>)}</tr></tbody></table></div>}</section>}
function SimpleTable({title,rows}:{title:string;rows:any[]}){if(!rows.length)return null;const labels:any={manager:'Менеджер',department:'Подразделение',revenue:'Продажи, ₽',units:'Продано, шт.',checks:'Количество чеков',clients:'Количество клиентов'};const keys=Object.keys(rows[0]);return <section className="panel"><h2>{title}</h2>{rows[0].department&&<SwitchableChart width="100%" height={280}><BarChart data={rows}><XAxis dataKey="department"/><YAxis tickFormatter={number}/><Tooltip formatter={value=>money(Number(value))}/><Bar dataKey="revenue" name="Продажи" fill="#2878ff"/></BarChart></SwitchableChart>}<div className="table-wrap"><table><thead><tr>{keys.map(x=><th key={x}>{labels[x]||x}</th>)}</tr></thead><tbody>{rows.map((row,i)=><tr key={i}>{keys.map(x=><td key={x}>{x==='revenue'?money(row[x]):x==='units'?number(row[x]):row[x]}</td>)}</tr>)}</tbody></table></div></section>}
function Details({data,close,pdfAction}:{data:any;close:()=>void;pdfAction?:import('react').ReactNode}){return <><div className="backdrop" onClick={close}/><div className="report-modal" data-pdf-detail><div className="period-modal-head"><h2>Детализация продаж</h2>{pdfAction}<button onClick={close}><X/></button></div><div className="table-wrap"><table><thead><tr>{['Дата','Документ','Клиент','Менеджер','Подразделение','Количество','Сумма','Цена','Скидка'].map(x=><th key={x}>{x}</th>)}</tr></thead><tbody>{data.items.map((x:any)=><tr key={`${x.id}-${x.document_number}`}><td>{date(x.sale_date)}</td><td>{x.document_number}</td><td>{x.client}</td><td>{x.manager}</td><td>{x.department}</td><td>{number(x.quantity)}</td><td>{money(x.amount)}</td><td>{money(x.actual_price)}</td><td>{percent(x.discount)}</td></tr>)}</tbody></table></div></div></>}
