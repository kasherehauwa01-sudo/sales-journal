import { SwitchableChart } from "../components/SwitchableChart";
import { FolderFilter } from "../components/FolderFilter";
import { BrandFilter } from "../components/BrandFilter";
import { CategoryTreeFilter } from "../components/CategoryTreeFilter";
import { MultiSelect } from "../components/MultiSelect";
import {SalesClientSelect} from "../components/SalesClientSelect";
import {ReportActions,ReportEmpty} from '../components/ReportActions';
import {useExplicitReport,reportJson,reportDownload} from '../hooks/useExplicitReport';
import {useMemo,useState} from 'react';
import {CartesianGrid,Legend,Line,LineChart,Tooltip,XAxis,YAxis} from 'recharts';
import {query} from '../api/client';
import {Empty,Loading} from '../components/States';
import {useApi} from '../hooks/useApi';
import {date,money,number,percent} from '../utils/format';

type PeriodKind='yesterday'|'current_week'|'previous_week'|'current_month'|'previous_month'|'year'|'custom';
type Group='day'|'week'|'month';type Metric='revenue'|'sales_count'|'items_count'|'average_check'|'average_items_per_sale';
type Comparison={current:number;previous:number;difference:number;change_percent:number|null};
type Point={index:number;period?:string;previous_period?:string;current?:Record<string,number|string>;previous?:Record<string,number|string>};
type Charts=Partial<Record<Group,{group_by:Group;points:Point[]}>>;
type ComparisonResult={chart_groupings?:Charts;period:{start:string;end:string};metrics:Record<Metric,Comparison>;chart:{group_by:Group;points:Point[]}};
type Report={chart_groupings?:Charts;comparisons?:{previous_period:ComparisonResult;previous_year:ComparisonResult};period:{start:string;end:string};requested_period:{start:string;end:string};previous_period:{start:string;end:string};warning?:string|null;metrics:Record<Metric,Comparison>;chart:{group_by:Group;points:Point[]}};
const iso=(d:Date)=>`${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`;
function dates(kind:PeriodKind){const now=new Date(),from=new Date(now),to=new Date(now),day=(now.getDay()+6)%7;if(kind==='yesterday'){from.setDate(from.getDate()-1);to.setDate(to.getDate()-1)}if(kind==='current_week')from.setDate(from.getDate()-day);if(kind==='previous_week'){from.setDate(from.getDate()-day-7);to.setDate(from.getDate()+6)}if(kind==='year')from.setMonth(0,1);if(kind==='current_month')from.setDate(1);if(kind==='previous_month'){from.setMonth(from.getMonth()-1,1);to.setDate(0)}return {date_from:iso(from),date_to:iso(to)}}
const periodOptions:Array<[PeriodKind,string]>=[['yesterday','Вчера'],['current_week','Текущая неделя'],['previous_week','Прошлая неделя'],['current_month','Текущий месяц'],['previous_month','Прошлый месяц'],['year','Год'],['custom','Произвольный период']];
const metricOptions:Array<[Metric,string]>=[['revenue','Выручка'],['sales_count','Количество продаж'],['items_count','Количество товаров'],['average_check','Средний чек'],['average_items_per_sale','Товаров в чеке']];
const metricMoney=(key:Metric)=>key==='revenue'||key==='average_check';const formatMetric=(key:Metric,value:number)=>metricMoney(key)?money(value):number(value);
const weekday = new Intl.DateTimeFormat("ru-RU", { weekday: "short", timeZone: "UTC" });
function chartDate(period: string | undefined, daily: boolean) {
  return daily && period ? `${date(period)}, ${weekday.format(new Date(period.slice(0, 10)))}` : date(period);
}

export function SalesDynamicsReportPage() {
  const [folders, setFolders] = useState<string[]>([]);
  const [brands, setBrands] = useState<string[]>([]);
  const [categories, setCategories] = useState<string[]>([]);
  const initial = dates("current_month");
  const [periodKind, setPeriodKind] = useState<PeriodKind>("current_month");
  const [dateFrom, setDateFrom] = useState(initial.date_from);
  const [dateTo, setDateTo] = useState(initial.date_to);
  const [departments, setDepartments] = useState<string[]>([]);
  const [manager, setManager] = useState<string[]>([]);
  const [buyerType, setBuyerType] = useState<string[]>([]);
  const [showPrevious,setShowPrevious]=useState(true),[showYear,setShowYear]=useState(true);
  const [selectedClients, setSelectedClients] = useState<string[]>([]);
  const [group, setGroup] = useState<Group | "">("");
  const [metric, setMetric] = useState<Metric>("revenue");
  const { data: filters } = useApi<{ departments: string[]; clients?: string[] }>("/filters");
  const { data: managers } = useApi<string[]>(
    "/integrations/clients-vr/managers",
  );
  const { data: buyerTypes } = useApi<string[]>(
    "/integrations/clients-vr/buyer-types",
  );
  const [article, setArticle] = useState("");
  const params = {
    article,
    date_from: dateFrom,
    date_to: dateTo,
    period_kind: periodKind,
    include_groupings: true,
    departments,
    manager,
    buyer_type: buyerType,
    brands,
    categories,
    folders,
    clients: selectedClients,
    include_both: true,
  };
  const controller = useExplicitReport(params, (p, signal) =>
    reportJson<Report>(`/reports/sales-dynamics?${query(p)}`, signal),
  );
  const { data, loading } = controller;
  function selectPeriod(value: PeriodKind) {
    setPeriodKind(value);
    setGroup("");
    if (value !== "custom") {
      const next = dates(value);
      setDateFrom(next.date_from);
      setDateTo(next.date_to);
    }
  }
  const previousComparison=data?.comparisons?.previous_period;
  const yearComparison=data?.comparisons?.previous_year;
  const chartData=useMemo(()=>{
    const grouping=group || data?.chart.group_by || "day";
    const previous=data?.comparisons?.previous_period.chart_groupings?.[grouping]?.points||data?.chart_groupings?.[grouping]?.points||data?.comparisons?.previous_period.chart.points||data?.chart.points||[],year=data?.comparisons?.previous_year.chart_groupings?.[grouping]?.points||data?.comparisons?.previous_year.chart.points||[];
    const currentCount=previous.filter(point=>point.current).length;
    const count=Math.max(currentCount,showPrevious?previous.length:0,showYear?year.length:0);
    return Array.from({length:count},(_,index)=>{
      const current=previous[index]?.current||year[index]?.current;
      return {index,period:previous[index]?.period||year[index]?.period,previous_period:previous[index]?.previous_period,year_period:year[index]?.previous_period,currentValue:current?Number(current[metric]):null,previousValue:previous[index]?.previous?Number(previous[index].previous![metric]):null,yearValue:year[index]?.previous?Number(year[index].previous![metric]):null};
    });
  },[data,group,metric,showPrevious,showYear]);
  const daily = (group || data?.chart.group_by) === "day";
  const previousRow = daily && showPrevious && chartData.some(point => point.previous_period);
  const yearRow = daily && showYear && chartData.some(point => point.year_period);
  const cards: Metric[] = [
    "revenue",
    "sales_count",
    "items_count",
    "average_check",
    "average_items_per_sale",
  ];
  return (
    <div className="page sales-dynamics-report">
      <div className="page-title">
        <div>
          <h1>Динамика продаж</h1>
          <p>Отчеты · сравнение с предыдущим периодом и прошлым годом</p>
        </div>
      </div>
      <section className="panel dynamics-filters">
        <div className="period-picker">
          {periodOptions.map(([key, label]) => (
            <button
              className={periodKind === key ? "active" : ""}
              onClick={() => selectPeriod(key)}
              key={key}
            >
              {label}
            </button>
          ))}
        </div>
        {periodKind === "custom" && (
          <div className="custom-dates">
            <label>
              Дата начала
              <input
                type="date"
                value={dateFrom}
                onChange={(e) => setDateFrom(e.target.value)}
              />
            </label>
            <label>
              Дата окончания
              <input
                type="date"
                min={dateFrom}
                value={dateTo}
                onChange={(e) => setDateTo(e.target.value)}
              />
            </label>
          </div>
        )}
        <div className="report-filters">
          <label>
            Подразделение
            <MultiSelect options={filters?.departments || []} value={departments} onChange={setDepartments} placeholder="Все подразделения" searchable showActions />
          </label>
          <label>Код / артикул<input value={article} onChange={event=>setArticle(event.target.value)} placeholder="Несколько кодов или артикулов через пробел или запятую" /></label>
          <BrandFilter value={brands} onChange={setBrands} />
          <div className="report-filter">
            <span>Категория</span>
            <CategoryTreeFilter value={categories} onChange={setCategories} includeReportFallbacks={false} />
          </div>
          <FolderFilter value={folders} onChange={setFolders} />
          <label>
            Менеджер
            <MultiSelect options={managers || []} value={manager} onChange={setManager} placeholder="Все менеджеры" searchable showActions />
          </label>
          <label>
            Вид покупателя
            <MultiSelect options={[...new Set(["Нет", ...(buyerTypes || [])])]} value={buyerType} onChange={setBuyerType} placeholder="Все виды покупателей" searchable showActions />
          </label>
          <label>
            Клиент
            <SalesClientSelect value={selectedClients} onChange={setSelectedClients} />
          </label>
        </div>
        <b className="selected-period">
          Выбранный период: {date(dateFrom)} — {date(dateTo)}
        </b>
        <ReportActions report={controller} />
        <div className="dynamics-comparison-checkboxes" role="group" aria-label="Отображать сравнения">
          <label><input type="checkbox" checked={showPrevious} onChange={event=>setShowPrevious(event.target.checked)}/>Предыдущий период</label>
          <label><input type="checkbox" checked={showYear} onChange={event=>setShowYear(event.target.checked)}/>Прошлый год</label>
        </div>
      </section>
      <ReportEmpty show={!data && !loading} />
      {!loading && data?.warning && (
        <div className="report-warning">{data.warning}</div>
      )}
      {loading ? (
        <Loading />
      ) : !data ? null : (
        <>
          {data.metrics.sales_count.current === 0 && (
            <Empty text="За выбранный период продажи не найдены" />
          )}
          <div className="kpis dynamics-kpis">
            {cards.map((key) => {
              const item = data.metrics[key],
                label = metricOptions.find((x) => x[0] === key)?.[1];
              return (
                <div className="kpi" key={key}>
                  <span>{label}</span>
                  <strong>{formatMetric(key, item.current)}</strong>
                  {[[showPrevious,"Предыдущий период",previousComparison?.metrics[key]||item],[showYear,"Прошлый год",yearComparison?.metrics[key]]].map(([show,title,comparison])=>{
                    const compared=comparison as Comparison|undefined;if(!show||!compared)return null;
                    return <div className="dynamics-card-comparison" key={String(title)}><small>{String(title)}: {formatMetric(key,compared.previous)}</small><small className={compared.difference>=0?"up":"down"}>{compared.difference>=0?"+":""}{formatMetric(key,compared.difference)} · {compared.change_percent==null?"Нет данных для сравнения":percent(compared.change_percent)}</small></div>;
                  })}
                </div>
              );
            })}
          </div>
          <section className="panel chart">
            <div className="section-title">
              <div>
                <h2>Динамика продаж</h2>
                <p>
                  {date(data.period.start)} — {date(data.period.end)} ·
                  {showPrevious&&<>Предыдущий период: {date(previousComparison?.period.start||data.previous_period.start)} — {date(previousComparison?.period.end||data.previous_period.end)} </>}
                  {showYear&&yearComparison&&<>Прошлый год: {date(yearComparison.period.start)} — {date(yearComparison.period.end)}</>}

                </p>
              </div>
              <div className="dynamics-controls">
                <select
                  value={metric}
                  onChange={(e) => setMetric(e.target.value as Metric)}
                >
                  {metricOptions.map(([key, label]) => (
                    <option value={key} key={key}>
                      {label}
                    </option>
                  ))}
                </select>
                <div className="chart-granularity">
                  {(
                    [
                      ["day", "По дням"],
                      ["week", "По неделям"],
                      ["month", "По месяцам"],
                    ] as const
                  ).map(([key, label]) => (
                    <button
                      className={
                        (group || data.chart.group_by) === key ? "active" : ""
                      }
                      onClick={() => setGroup(key)}
                      key={key}
                    >
                      {label}
                    </button>
                  ))}
                </div>
              </div>
            </div>
            {chartData.length ? (
              <SwitchableChart width="100%" height={340}>
                <LineChart
                  data={chartData}
                  margin={{ left: 32, right: 16, top: 8, bottom: 8 }}
                >
                  <CartesianGrid strokeDasharray="3 3" />
                  <XAxis
                    dataKey="index"
                    tickFormatter={value => chartDate(chartData[value]?.period, daily)}
                    minTickGap={12}
                    height={30 + 16 * (Number(previousRow) + Number(yearRow))}
                    tick={daily ? ({ x, y, payload }) => {
                      const point = chartData[payload.value];
                      return (
                        <g transform={`translate(${x},${y})`} textAnchor="middle" fontSize={12}>
                          <text y={12} fill="#2878ff">{chartDate(point.period, true)}</text>
                          {previousRow && <text y={28} fill="#9b6cff">{chartDate(point.previous_period, true)}</text>}
                          {yearRow && <text y={previousRow ? 44 : 28} fill="#10a087">{chartDate(point.year_period, true)}</text>}
                        </g>
                      );
                    } : true}
                  />
                  <YAxis width={110} tickFormatter={number} />
                  <Tooltip
                    labelFormatter={(_,items)=>chartDate(items?.[0]?.payload?.period, daily)}
                    formatter={(value,name,item)=>[`${formatMetric(metric,Number(value))} · ${chartDate(item.dataKey === "yearValue" ? item.payload.year_period : item.dataKey === "previousValue" ? item.payload.previous_period : item.payload.period, daily)}`,String(name)]}
                  />
                  <Legend />
                  <Line isAnimationActive={false}
                    type="monotone"
                    dataKey="currentValue"
                    name="Текущий период"
                    stroke="#2878ff"
                    strokeWidth={3}
                  />
                  {showPrevious&&(<Line isAnimationActive={false}
                    type="monotone"
                    dataKey="previousValue"
                    name="Предыдущий период"
                    stroke="#9b6cff"
                    strokeDasharray="6 4"
                    strokeWidth={2}
                  />)}
                  {showYear&&<Line isAnimationActive={false} type="monotone" dataKey="yearValue" name="Прошлый год" stroke="#10a087" strokeDasharray="3 3" strokeWidth={2}/>}
                </LineChart>
              </SwitchableChart>
            ) : (
              <Empty text="За выбранный период продажи не найдены" />
            )}
          </section>
          <section className="panel">
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Период</th>
                    <th>Выручка</th>
                    <th>Продажи</th>
                    <th>Товары</th>
                    <th>Средний чек</th>
                    <th>Товаров в чеке</th>
                  </tr>
                </thead>
                <tbody>
                  {data.chart.points
                    .filter((x) => x.current)
                    .map((row) => (
                      <tr key={row.index}>
                        <td>{date(row.period)}</td>
                        <td>{money(Number(row.current?.revenue || 0))}</td>
                        <td>{number(Number(row.current?.sales_count || 0))}</td>
                        <td>{number(Number(row.current?.items_count || 0))}</td>
                        <td>
                          {money(Number(row.current?.average_check || 0))}
                        </td>
                        <td>
                          {number(
                            Number(row.current?.average_items_per_sale || 0),
                          )}
                        </td>
                      </tr>
                    ))}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}
    </div>
  );
}
