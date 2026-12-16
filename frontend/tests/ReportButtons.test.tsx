import { StrictMode, type PropsWithChildren } from "react";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { RfmReportPage } from "../src/pages/RfmReportPage";
import { ProductSalesReportPage } from "../src/pages/ProductSalesReportPage";
import { CategoryAnalyticsReportPage } from "../src/pages/CategoryAnalyticsReportPage";
import { PromotionCandidatesPage } from "../src/pages/PromotionCandidatesPage";
import { SalesDynamicsReportPage } from "../src/pages/SalesDynamicsReportPage";
import { StoreAnalyticsReportPage } from "../src/pages/StoreAnalyticsReportPage";
vi.mock("recharts", () => {
  const Box = ({ children }: PropsWithChildren) => <div>{children}</div>;
  const N = () => null;
  return {
    ResponsiveContainer: Box,
    LineChart: Box,
    BarChart: ({children, data}: PropsWithChildren<{data: unknown}>) => <div data-testid="category-bars-data" data-rows={JSON.stringify(data)}>{children}</div>,
    PieChart: Box,
    CartesianGrid: N,
    Legend: N,
    Line: N,
    Bar: N,
    Pie: N,
    Cell: N,
    Tooltip: N,
    XAxis: N,
    YAxis: N,
  };
});
const product = {
  key: "code:1",
  code: "1",
  article: "A1",
  name: "Товар1",
  units: 5,
  revenue: 100,
  checks: 1,
  clients: 1,
  average_price: 20,
  discount_amount: 0,
  average_discount: 0,
  last_sale: "2026-01-10",
  revenue_share: 100,
};
const category = {
  category: "Категория1",
  current_revenue: 100,
  previous_revenue: 50,
  current_units: 5,
  current_checks: 1,
  current_average_check: 100,
  current_share: 100,
  previous_share: 100,
  share_change_pp: 0,
  revenue_change: 50,
  revenue_change_percent: 100,
  contribution_percent: 100,
};
const client = {
  client: "Клиент1",
  client_key: "client1",
  segment: "Новые",
  tags: [],
  r_score: 5,
  f_score: 3,
  m_score: 4,
  rfm_code: "534",
  last_purchase: "2026-01-10",
  first_purchase: "2026-01-01",
  recency_days: 1,
  frequency: 2,
  purchases_per_month: 2,
  average_interval: 1,
  cycle_overdue: 0,
  monetary: 100,
  average_check: 50,
  units: 5,
  unique_products: 1,
  departments_count: 1,
};
const period = { start: "2026-01-01", end: "2026-01-10" };
const metrics = Object.fromEntries(
  [
    "revenue",
    "units",
    "checks",
    "average_check",
    "categories",
    "sales_count",
    "items_count",
    "average_items_per_sale",
    "items",
    "items_per_check",
    "average_discount",
  ].map((k) => [
    k,
    { current: 100, previous: 50, difference: 50, change_percent: 100 },
  ]),
);
function fixture(path: string): unknown {
  const route = path.split("?")[0];
  if(route==='/reports/product-sales/catalog/category-tree')return {nodes:[{id:'p',name:'Родитель',children:[{id:'a',name:'Категория1',value:'Категория1',section:'Категория1',children:[]},{id:'b',name:'Категория2',value:'Категория2',section:'Категория2',children:[]}]}]};
  if (route.includes("/sales-dynamics/client-directory")) return {items:["Клиент1","Клиент2"],next_cursor:null};
  if (route === "/reports/product-analytics/catalog-options/brand") return ["Бренд1", "Бренд2"];
  if (route === "/filters") return { departments: ["Магазин1", "Магазин2"], clients: ["Клиент1","Клиент2"] };
  if (route.endsWith("/managers") && !route.includes("product-sales"))
    return ["Менеджер1", "Менеджер2"];
  if (route.endsWith("/buyer-types")) return ["Розница", "Оптовик"];
  if (route === "/reports/product-sales/sets")
    return [{ id: 1, name: "Набор1", products: [product] }];
  if (route === "/reports/rfm")
    return {
      kpi: { total_clients: 1 },
      segments: [
        {
          segment: "Новые",
          clients: 1,
          client_share: 1,
          revenue: 100,
          revenue_share: 1,
          average_check: 50,
          average_purchases: 2,
          average_recency: 1,
        },
      ],
      clients: {
        items: [client],
        total: 2,
        page: Number(new URLSearchParams(path.split("?")[1]).get("page") || 1),
        pages: 2,
      },
      settings: {
        new_days: 30,
        lost_days: 90,
        sleeping_cycle: 2,
        lost_cycle: 3,
        boundaries: {},
      },
      clients_vr: { metadata_available: true },
    };
  if (route.includes("/rfm/clients/"))
    return [{ month: "2026-01", revenue: 100, purchases: 2 }];
  if (route === "/reports/category-analytics")
    return {
      period,
      previous_period: period,
      year_comparison: {categories: [category], period, metrics, growth_drivers: [], decline_drivers: []},
      metrics,
      categories: [category],
      category_options: ["Категория1"],
      structure: [],
      growth_drivers: [],
      decline_drivers: [],
    };
  if (route.includes("/category-analytics/") && route.endsWith("/details"))
    return {
      category,
      products: [{ ...product, share: 100, revenue_change: 50 }],
      group_by: "day",
      points: [],
    };
  if (route === "/reports/store-analytics")
    return {
      period,
      previous_period: period,
      metrics,
      stores: [{ store: "Магазин1", metrics }],
    };
  if (route.includes("/store-analytics/stores/"))
    return route.endsWith("/dynamics")
      ? { group_by: "day", points: [] }
      : { items: [] };
  if (route === "/reports/sales-dynamics")
    return {
      period,
      requested_period: period,
      previous_period: period,
      metrics,
      chart: { group_by: "day", points: [] },
    };
  if (route === "/reports/promotion-candidates")
    return {
      items: [
        {
          ...product,
          category: "Категория1",
          reasons: ["Продажи падают"],
          stop_factors: [],
          status: "Кандидат",
          units_30: 2,
          units_previous_30: 4,
          units_60_90: 5,
          monthly_units: 2,
        },
      ],
      total: 1,
      table_limit: 500,
      summary: { candidates: 1, stale: 0, excess: 0, decline: 1 },
      catalog_available: true,
      limitations: [],
    };
  if (route === "/reports/promotion-candidates/history")
    return { items: [], message: "История готова" };
  if (route === "/reports/product-sales/summary")
    return { current: { ...product, items_per_check: 5 } };
  if (route === "/reports/product-sales/products") return { items: [product] };
  if (route === "/reports/product-sales/receipts") return {items:[],total:0,page:1,pages:1};
  if (route === "/reports/product-sales/details") return { items: [] };
  return [];
}
const json = (v: unknown, status = 200) =>
  new Response(JSON.stringify(v), { status });
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((r) => (resolve = r));
  return { promise, resolve };
}
const pathOf = (url: string) => url.slice(url.indexOf("/api") + 4);
const main = (p: string) =>
  /^\/reports\/(rfm|category-analytics|store-analytics|sales-dynamics)(\?|$)/.test(
    p,
  ) ||
  /^\/reports\/promotion-candidates(\?|$|\/history)/.test(p) ||
  /^\/reports\/product-sales\/(summary|products\?|dynamics|managers|departments)/.test(
    p,
  );
let fetchMock: ReturnType<typeof vi.fn>,
  heavy: ReturnType<typeof vi.fn>,
  active: number,
  peak: number;
beforeEach(() => {
  active = peak = 0;
  heavy = vi.fn(async (p: string) => json(fixture(p)));
  fetchMock = vi.fn((url: string, init?: RequestInit) => {
    const p = pathOf(String(url));
    if (main(p)) {
      active++;
      peak = Math.max(peak, active);
      return Promise.resolve(heavy(p, init)).finally(() => active--);
    }
    return Promise.resolve(json(fixture(p)));
  });
  vi.stubGlobal("fetch", fetchMock);
  Object.defineProperty(URL, "createObjectURL", {
    configurable: true,
    value: vi.fn(() => "blob:report"),
  });
  Object.defineProperty(URL, "revokeObjectURL", {
    configurable: true,
    value: vi.fn(),
  });
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
});
afterEach(() => {
  // Covers initial, generated, and detail views exercised by this suite.
  expect(screen.queryAllByRole("button", { name: /PDF/i })).toHaveLength(0);
  expect(fetchMock.mock.calls.some(([url]) => String(url).includes("/reports/pdf"))).toBe(false);
  cleanup();
  vi.unstubAllGlobals();
});
const pages = [
  {
    name: "RFM",
    Component: RfmReportPage,
    label: "Клиент",
    value: "Клиент1",
    next: "Клиент2",
    count: 1,
  },
  {
    name: "Товары",
    Component: ProductSalesReportPage,
    label: "Менеджер",
    value: "Менеджер1",
    next: "Менеджер2",
    count: 5,
  },
  {
    name: "Категории",
    Component: CategoryAnalyticsReportPage,
    label: "Менеджер",
    value: "Менеджер1",
    next: "Менеджер2",
    count: 1,
  },
  {
    name: "Кандидаты",
    Component: PromotionCandidatesPage,
    label: "Категория",
    value: "Категория1",
    next: "Категория2",
    count: 1,
  },
  {
    name: "Динамика",
    Component: SalesDynamicsReportPage,
    label: "Клиент",
    value: "Клиент1",
    next: "Клиент2",
    count: 1,
  },
  {
    name: "Магазины",
    Component: StoreAnalyticsReportPage,
    label: "Менеджер",
    value: "Менеджер1",
    next: "Менеджер2",
    count: 1,
  },
];
const build = () => screen.getByRole("button", { name: "Сформировать отчёт" });
async function prepare(name: string) {
  if (name === "Товары")
    fireEvent.click(await screen.findByRole("button", { name: /Набор1/ }));
  else if (name === "RFM")
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
  else await waitFor(() => expect(fetchMock.mock.calls.some(([url]) => String(url).includes("/clients-vr/managers"))).toBe(true));
}
async function selectManagers(values: string[]) {
  const label = screen.getByText("Менеджер", { selector: "label" });
  fireEvent.click(within(label).getByRole("button"));
  fireEvent.click(within(label).getByRole("button", { name: "Сбросить" }));
  for (const value of values)
    fireEvent.click(await within(label).findByRole("checkbox", { name: value }));
  fireEvent.mouseDown(document.body);
}
async function editFilter(page:{name:string;label:string},value:string){
  if(page.label==='Категория'){fireEvent.click(screen.getByRole('button',{name:'Категория'}));fireEvent.click(screen.getByRole('button',{name:'Сбросить'}));const expand=await screen.findByRole('button',{name:'Развернуть: Родитель'}).catch(()=>null);if(expand)fireEvent.click(expand);fireEvent.click(await screen.findByRole('checkbox',{name:value}));fireEvent.mouseDown(document.body);return;}
  if (page.label === "Менеджер") { await selectManagers(value ? [value] : []); return; }
  if(page.name!=="Динамика"){fireEvent.change(screen.getByLabelText(page.label),{target:{value}});return;}
  fireEvent.click(screen.getByRole("button",{name:"Клиент"}));
  const clear=screen.queryByRole("button",{name:"Очистить"});if(clear)fireEvent.click(clear);
  fireEvent.click(await screen.findByRole("checkbox",{name:value}));
  fireEvent.mouseDown(document.body);
}
async function finish(count: number) {
  await waitFor(() => expect(heavy).toHaveBeenCalledTimes(count));
  await waitFor(() =>
    expect((build() as HTMLButtonElement).disabled).toBe(false),
  );
}
for (const page of pages)
  describe(page.name, () => {
    it("opens/edits/rerenders without calculations", async () => {
      const { Component } = page;
      const view = render(
        <StrictMode>
          <Component />
        </StrictMode>,
      );
      await prepare(page.name);
      expect(screen.getByText("Сформируйте отчёт")).toBeTruthy();
      await editFilter(page,page.value);
      view.rerender(
        <StrictMode>
          <Component />
        </StrictMode>,
      );
      expect(heavy).not.toHaveBeenCalled();
    });
    it("captures one snapshot and rejects double clicks, including before rerender", async () => {
      const { Component } = page;
      render(<Component />);
      await prepare(page.name);
      await editFilter(page,page.value);
      const reply = deferred<Response>();
      heavy.mockReturnValueOnce(reply.promise);
      const b = build();
      act(() => {
        fireEvent.click(b);
        fireEvent.click(b);
      });
      expect(heavy).toHaveBeenCalledTimes(1);
      expect(
        (
          screen.getByRole("button", {
            name: "Формируется отчёт…",
          }) as HTMLButtonElement
        ).disabled,
      ).toBe(true);
      await editFilter(page,page.next);
      await act(async () =>
        reply.resolve(json(fixture(heavy.mock.calls[0][0]))),
      );
      await finish(page.count);
      expect(peak).toBe(1);
      for (const [p, init] of heavy.mock.calls) {
        const sent = init?.body ? String(init.body) : decodeURIComponent(p);
        expect(sent).toContain(page.value);
        expect(sent).not.toContain(page.next);
      }
      expect(screen.getByText(/Параметры изменены/)).toBeTruthy();
    });
    it("503 has no automatic retry and manual retry uses the original snapshot", async () => {
      const { Component } = page;
      render(<Component />);
      await prepare(page.name);
      await editFilter(page,page.value);
      heavy.mockResolvedValueOnce(json({}, 503));
      fireEvent.click(build());
      await screen.findByText(/Сервер занят или недостаточно памяти/);
      await editFilter(page,page.next);
      await act(async () => {
        await new Promise((r) => setTimeout(r, 350));
      });
      expect(heavy).toHaveBeenCalledTimes(1);
      fireEvent.click(screen.getByRole("button", { name: "Повторить запрос" }));
      await finish(page.count + 1);
      for (const [p, init] of heavy.mock.calls)
        expect(
          init?.body ? String(init.body) : decodeURIComponent(p),
        ).toContain(page.value);
    });
  });
it("history tab is explicitly loaded without simultaneously calculating candidates", async () => {
  render(<PromotionCandidatesPage />);
  fireEvent.click(
    screen.getByRole("button", { name: "История эффективности акций" }),
  );
  expect(heavy).not.toHaveBeenCalled();
  fireEvent.click(build());
  await screen.findByText("История готова");
  expect(heavy).toHaveBeenCalledTimes(1);
  expect(heavy.mock.calls[0][0]).toBe("/reports/promotion-candidates/history");
  fireEvent.click(screen.getByRole("button", { name: "Кандидаты" }));
  expect(heavy).toHaveBeenCalledTimes(1);
  fireEvent.click(build());
  await screen.findByText("Товар1");
  expect(heavy).toHaveBeenCalledTimes(2);
});
it("RFM pagination/history/Excel use the displayed report rather than draft filters", async () => {
  render(<RfmReportPage />);
  fireEvent.change(screen.getByLabelText("Клиент"), {
    target: { value: "Клиент1" },
  });
  fireEvent.click(build());
  await finish(1);
  fireEvent.change(screen.getByLabelText("Клиент"), {
    target: { value: "Черновик" },
  });
  fireEvent.click(screen.getByRole("button", { name: "→" }));
  await finish(2);
  expect(decodeURIComponent(heavy.mock.calls[1][0])).toContain(
    "search=Клиент1",
  );
  expect(heavy.mock.calls[1][0]).toContain("page=2");
  fireEvent.click(screen.getByText("Клиент1"));
  await screen.findByText("Карточка клиента");
  fireEvent.click(screen.getByRole("button", { name: /Закрыть/ }));
  fireEvent.click(screen.getByRole("button", { name: "Полный Excel" }));
  await waitFor(() => expect(URL.createObjectURL).toHaveBeenCalledTimes(1));
  const exports = fetchMock.mock.calls.filter(([url]) =>
    String(url).includes("/rfm/export"),
  );
  expect(exports).toHaveLength(1);
  expect(decodeURIComponent(exports[0][0])).toContain("search=Клиент1");
});
it("dynamics grouping and metric switching are local", async () => {
  render(<SalesDynamicsReportPage />);
  fireEvent.click(build());
  await finish(1);
  fireEvent.click(screen.getByRole("button", { name: "По неделям" }));
  fireEvent.change(screen.getByDisplayValue("Выручка"), {
    target: { value: "items_count" },
  });
  expect(heavy).toHaveBeenCalledTimes(1);
  fireEvent.click(build());
  await finish(2);
  expect(heavy.mock.calls[1][0]).toContain("include_groupings=true");
  expect(heavy.mock.calls[1][0]).not.toContain("group_by=");
});
it("product-sales grouping waits for the button and its five requests are sequential", async () => {
  render(<ProductSalesReportPage />);
  await prepare("Товары");
  fireEvent.click(build());
  await finish(5);
  fireEvent.click(screen.getAllByRole("button", { name: "Неделя" })[1]);
  expect(heavy).toHaveBeenCalledTimes(5);
  fireEvent.click(build());
  await finish(10);
  expect(heavy.mock.calls[7][0]).toContain("group_by=week");
  expect(peak).toBe(1);
});
it("product-sales validates a missing selection before requesting reports", async () => {
  render(<ProductSalesReportPage />);
  fireEvent.click(build());
  await screen.findByText("Выберите хотя бы один товар");
  expect(heavy).not.toHaveBeenCalled();
});
it("category details retain report filters when draft changes", async () => {
  render(<CategoryAnalyticsReportPage />);
  await selectManagers(["Менеджер1"]);
  fireEvent.click(build());
  await finish(1);
  await selectManagers(["Менеджер2"]);
  fireEvent.click(screen.getByText("Категория1", { selector: "b" }));
  await screen.findByText("Детализация категории");
  const calls = () =>
    fetchMock.mock.calls.filter(([url]) => String(url).includes("/details?"));
  expect(calls()).toHaveLength(1);
  expect(decodeURIComponent(calls()[0][0])).toContain("manager=Менеджер1");
  await selectManagers([]);
  expect(calls()).toHaveLength(1);
});
it("store details use the report snapshot for both requests", async () => {
  render(<StoreAnalyticsReportPage />);
  await selectManagers(["Менеджер1"]);
  fireEvent.click(build());
  await finish(1);
  await selectManagers(["Менеджер2"]);
  fireEvent.click(screen.getByText("Магазин1", { selector: "b" }));
  await screen.findByText("Детализация магазина");
  const calls = fetchMock.mock.calls.filter(([url]) =>
    String(url).includes("/store-analytics/stores/"),
  );
  expect(calls).toHaveLength(2);
  for (const [url] of calls)
    expect(decodeURIComponent(url)).toContain("manager=Менеджер1");
});
it("cancelled responses cannot become generated results", async () => {
  const reply = deferred<Response>();
  heavy.mockReturnValueOnce(reply.promise);
  render(<SalesDynamicsReportPage />);
  fireEvent.click(build());
  const signal = heavy.mock.calls[0][1].signal as AbortSignal;
  fireEvent.click(screen.getByRole("button", { name: "Прекратить ожидание" }));
  expect(signal.aborted).toBe(true);
  await act(async () =>
    reply.resolve(json(fixture("/reports/sales-dynamics"))),
  );
  await screen.findByText(/Расчёт на сервере может продолжаться/);
  expect(heavy).toHaveBeenCalledTimes(1);
  expect(screen.getByText("Сформируйте отчёт")).toBeTruthy();
});
for (const page of pages.filter((p) => p.name !== "Динамика"))
  it(`${page.name}: Excel is guarded and exports the successful snapshot`, async () => {
    const { Component } = page;
    render(<Component />);
    await prepare(page.name);
    await editFilter(page,page.value);
    fireEvent.click(build());
    await finish(page.count);
    await editFilter(page,page.next);
    const reply = deferred<Response>(),
      original = fetchMock.getMockImplementation()!;
    let first = true;
    fetchMock.mockImplementation((url: string, init?: RequestInit) => {
      if (String(url).includes("/export") && first) {
        first = false;
        return reply.promise;
      }
      return original(url, init);
    });
    const name =
      page.name === "RFM"
        ? "Полный Excel"
        : page.name === "Товары"
          ? "Выгрузить Excel"
          : "Выгрузить в Excel";
    const button = screen.getByRole("button", { name });
    act(() => {
      fireEvent.click(button);
      fireEvent.click(button);
    });
    fireEvent.click(build());
    const calls = () =>
      fetchMock.mock.calls.filter(([url]) => String(url).includes("/export"));
    expect(calls()).toHaveLength(1);
    const [url, init] = calls()[0];
    const sent = init?.body ? String(init.body) : decodeURIComponent(url);
    expect(sent).toContain(page.value);
    expect(sent).not.toContain(page.next);
    expect(screen.getByText("Формируется Excel…")).toBeTruthy();
    expect(heavy).toHaveBeenCalledTimes(page.count);
    await act(async () => reply.resolve(new Response("xlsx")));
    await waitFor(() => expect(URL.createObjectURL).toHaveBeenCalledTimes(1));
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:report");
  });

it("category comparison switches are local and Today is absent", async () => {
  const base = fixture("/reports/category-analytics") as Record<string, unknown>;
  heavy.mockResolvedValueOnce(json({...base, growth_drivers:[category], year_comparison:{period,metrics,growth_drivers:[{...category,category:"Рост прошлого года"}],decline_drivers:[{...category,category:"Падение прошлого года",revenue_change:-50}]}}));
  render(<CategoryAnalyticsReportPage />);
  expect(screen.queryByRole("button", {name:"Сегодня"})).toBeNull();
  fireEvent.click(build()); await finish(1);
  expect(screen.getAllByText(/Сравнение с аналогичным периодом в прошлом году:/)).toHaveLength(5);
  expect(screen.getAllByText(/Сравнение с прошлым периодом:/)).toHaveLength(5);
  const buttons = screen.getAllByRole("button", {name:"Предыдущий год"});
  fireEvent.click(buttons[1]);fireEvent.click(buttons[2]);
  expect(screen.getByText("Рост прошлого года")).toBeTruthy();
  expect(screen.getByText("Падение прошлого года")).toBeTruthy();
  expect(heavy).toHaveBeenCalledTimes(1);
});

it("category product opens scoped sales then sale card", async () => {
  const original = fetchMock.getMockImplementation()!;
  fetchMock.mockImplementation((url:string, init?:RequestInit) => {
    if (String(url).includes("/product-sales/list")) return Promise.resolve(json({items:[{id:7,sale_date:"2026-01-05",document_number:"DOC7",department:"Магазин1",total_amount:"100",base_amount:"120",discount_percent:"10",author:"Автор",price_type:"Розничная"}],page:1,pages:1,total:1}));
    if (String(url).endsWith("/sales/7")) return Promise.resolve(json({id:7,sale_date:"2026-01-05",document_number:"DOC7",department:"Магазин1",total_amount:"100",items:[]}));
    return original(url,init);
  });
  render(<CategoryAnalyticsReportPage />);
  await selectManagers(["Менеджер1"]);
  fireEvent.click(build());await finish(1);
  await selectManagers(["Менеджер2"]);
  fireEvent.click(screen.getByText("Категория1",{selector:"b"}));
  await screen.findByText("Детализация категории");
  fireEvent.keyDown(screen.getByRole("button",{name:"Продажи товара Товар1"}),{key:"Enter"});
  await screen.findByRole("dialog",{name:"Продажи товара"});
  expect(screen.getByText("Базовая")).toBeTruthy();
  const [url] = fetchMock.mock.calls.find(([url]) => String(url).includes("/product-sales/list"))!;
  expect(decodeURIComponent(url)).toContain("manager=Менеджер1");
  expect(decodeURIComponent(url)).toContain("code=1");
  fireEvent.click(screen.getByRole("button",{name:"Открыть продажу DOC7"}));
  await screen.findByRole("dialog",{name:"Карточка продажи"});
});


it("category revenue chart switches year data without new requests", async () => {
  const base = fixture("/reports/category-analytics") as Record<string, unknown>;
  heavy.mockResolvedValueOnce(json({...base, year_comparison:{period:{start:"2025-01-01",end:"2025-01-10"},metrics,categories:[{...category,previous_revenue:75}],growth_drivers:[],decline_drivers:[]}}));
  render(<CategoryAnalyticsReportPage />);
  fireEvent.click(build());await finish(1);
  const chart = () => JSON.parse(screen.getByTestId("category-bars-data").getAttribute("data-rows")!);
  expect(chart()[0].previous_revenue).toBe(50);
  fireEvent.click(screen.getAllByRole("button",{name:"Предыдущий год"})[0]);
  expect(chart()[0].previous_revenue).toBe(75);
  expect(chart()[0].current_revenue).toBe(100);
  expect(screen.getByText(/аналогичным периодом прошлого года:/)).toBeTruthy();
  fireEvent.click(screen.getAllByRole("button",{name:"Предыдущий период"})[0]);
  expect(chart()[0].previous_revenue).toBe(50);
  expect(heavy).toHaveBeenCalledTimes(1);
});

for (const page of pages.filter(page => ["Товары", "Категории", "Магазины", "Динамика"].includes(page.name)))
  it(`${page.name}: sends multiple managers, retail and brand in the generated snapshot`, async () => {
    const { Component } = page;
    render(<Component />);
    await prepare(page.name);
    await selectManagers(["Менеджер1", "Менеджер2"]);
    for (const [title, values] of [["Вид покупателя", ["Розница", "Оптовик"]], ["Бренд", ["Бренд1", "Бренд2"]]] as const) {
      const label = screen.getByText(title, { selector: "label" });
      fireEvent.click(within(label).getByRole("button"));
      for (const value of values) fireEvent.click(await within(label).findByRole("checkbox", { name: value }));
      fireEvent.mouseDown(document.body);
    }
    if (page.name === "Динамика") {
      const department = screen.getByText("Подразделение", { selector: "label" });
      fireEvent.click(within(department).getByRole("button"));
      fireEvent.click(await within(department).findByRole("checkbox", { name: "Магазин1" }));
      fireEvent.click(await within(department).findByRole("checkbox", { name: "Магазин2" }));
      fireEvent.mouseDown(document.body);
    }
    expect(heavy).not.toHaveBeenCalled();
    fireEvent.click(build());
    await finish(page.count);
    for (const [path, init] of heavy.mock.calls) {
      if (init?.body) {
        const sent = JSON.parse(String(init.body));
        expect(sent.manager).toEqual(["Менеджер1", "Менеджер2"]);
        expect(sent.buyer_type).toEqual(["Розница", "Оптовик"]);
        expect(sent.brands).toEqual(["Бренд1", "Бренд2"]);
      } else {
        const sent = new URLSearchParams(path.split("?")[1]);
        expect(sent.getAll("manager")).toEqual(["Менеджер1", "Менеджер2"]);
        expect(sent.getAll("buyer_type")).toEqual(["Розница", "Оптовик"]);
        expect(sent.getAll("brands")).toEqual(["Бренд1", "Бренд2"]);
        if (page.name === "Динамика") expect(sent.getAll("departments")).toEqual(["Магазин1", "Магазин2"]);
      }
    }
  });

it("product sales explains a stale backend rejecting multiple buyer types and stops the request sequence", async () => {
  render(<ProductSalesReportPage />);
  await prepare("Товары");
  const label = screen.getByText("Вид покупателя", { selector: "label" });
  fireEvent.click(within(label).getByRole("button"));
  fireEvent.click(await within(label).findByRole("checkbox", { name: "Розница" }));
  fireEvent.click(await within(label).findByRole("checkbox", { name: "Оптовик" }));
  fireEvent.mouseDown(document.body);
  heavy.mockResolvedValueOnce(json({ detail: [
    { type: "string_type", loc: ["body", "buyer_type"], input: ["Розница", "Оптовик"] },
  ] }, 422));
  fireEvent.click(build());
  expect(await screen.findByText(/Работающий backend не поддерживает множественный выбор/)).toBeTruthy();
  expect(heavy).toHaveBeenCalledTimes(1);
  expect(screen.queryByText("Ошибка 500")).toBeNull();
});

for (const selected of [[], ["Розница"], ["Розница", "Оптовик"]]) {
  it(`product sales sends ${selected.length} buyer choices in a compatible shape for report and Excel`, async () => {
    render(<ProductSalesReportPage />);
    await prepare("Товары");
    if (selected.length) {
      const label = screen.getByText("Вид покупателя", { selector: "label" });
      fireEvent.click(within(label).getByRole("button"));
      for (const value of selected) fireEvent.click(await within(label).findByRole("checkbox", { name: value }));
      fireEvent.mouseDown(document.body);
    }
    fireEvent.click(build());
    await finish(5);
    const expected = selected.length === 0 ? null : selected.length === 1 ? selected[0] : selected;
    for (const [, init] of heavy.mock.calls) {
      const sent = JSON.parse(String(init.body));
      expect(sent.manager).toBeNull();
      expect(sent.buyer_type).toEqual(expected);
      // This models the old backend's actual nullable string schema, without
      // changing or flattening the multiple-selection contract.
      if (selected.length <= 1) expect(sent.buyer_type === null || typeof sent.buyer_type === "string").toBe(true);
    }
    fireEvent.click(screen.getByRole("button", { name: "Выгрузить Excel" }));
    await waitFor(() => expect(URL.createObjectURL).toHaveBeenCalledTimes(1));
    const [, init] = fetchMock.mock.calls.find(([url]) => String(url).includes("/product-sales/export"))!;
    expect(JSON.parse(String(init.body)).buyer_type).toEqual(expected);
    expect(JSON.parse(String(init.body)).manager).toBeNull();
  });
}
it('category drawer opens before response, rejects double requests and reuses a report-scoped result',async()=>{
 render(<CategoryAnalyticsReportPage/>);fireEvent.click(build());await finish(1);
 const reply=deferred<Response>();const original=fetchMock.getMockImplementation()!;
 fetchMock.mockImplementation((url:string,init?:RequestInit)=>String(url).includes('/details?')?reply.promise:original(url,init));
 const row=screen.getByText('Категория1',{selector:'b'});
 act(()=>{fireEvent.click(row);fireEvent.click(row)});
 const dialog=screen.getByRole('dialog',{name:'Статистика категории: Категория1'});
 expect(within(dialog).getByText('Загружаем статистику категории…')).toBeTruthy();
 expect(within(dialog).getByText('Выручка')).toBeTruthy();
 const requests=()=>fetchMock.mock.calls.filter(([u])=>String(u).includes('/details?'));
 expect(requests()).toHaveLength(1);
 await act(async()=>reply.resolve(json(fixture('/reports/category-analytics/a/details'))));
 await within(dialog).findByText('ТОП товаров категории');
 fireEvent.click(within(dialog).getByRole('button',{name:'Закрыть'}));
 fireEvent.click(row);await screen.findByText('ТОП товаров категории');expect(requests()).toHaveLength(1);
 fireEvent.click(screen.getByRole('button',{name:'Закрыть'}));fireEvent.click(build());await finish(2);
 fireEvent.click(screen.getByText('Категория1',{selector:'b'}));await waitFor(()=>expect(requests()).toHaveLength(2));
});
it('category error stays in drawer and permits explicit retry',async()=>{
 render(<CategoryAnalyticsReportPage/>);fireEvent.click(build());await finish(1);
 const original=fetchMock.getMockImplementation()!;let failed=true;
 fetchMock.mockImplementation((u:string,init?:RequestInit)=>String(u).includes('/details?')?Promise.resolve(failed?json({detail:'Временная ошибка категории'},502):json(fixture('/reports/category-analytics/a/details'))):original(u,init));
 fireEvent.click(screen.getByText('Категория1',{selector:'b'}));
 const retry=await screen.findByRole('button',{name:'Повторить загрузку категории'});failed=false;fireEvent.click(retry);await screen.findByText('ТОП товаров категории');
});
it('large category groups use JSON for report and Excel without oversized URLs',async()=>{
 const original=fetchMock.getMockImplementation()!;
 const children=Array.from({length:100},(_,i)=>({id:String(i),name:'Длинное название подкатегории '+i,value:'Длинное название подкатегории '+i,children:[]}));
 fetchMock.mockImplementation((u:string,init?:RequestInit)=>String(u).includes('/catalog/category-tree')?Promise.resolve(json({nodes:[{id:'p',name:'Большая категория',children}]})):original(u,init));
 render(<CategoryAnalyticsReportPage/>);fireEvent.click(screen.getByRole('button',{name:'Категория'}));fireEvent.click(await screen.findByRole('checkbox',{name:'Большая категория'}));fireEvent.mouseDown(document.body);
 fireEvent.click(build());await finish(1);
 expect(heavy.mock.calls[0][0]).toBe('/reports/category-analytics');
 expect(heavy.mock.calls[0][1].method).toBe('POST');expect(JSON.parse(heavy.mock.calls[0][1].body).categories).toHaveLength(100);
 fireEvent.click(screen.getByRole('button',{name:'Выгрузить в Excel'}));
 await waitFor(()=>expect(fetchMock.mock.calls.some(([u,init])=>String(u).endsWith('/category-analytics/export/xlsx')&&init?.method==='POST')).toBe(true));
});
it('closing a pending category holds admission and caches the late response',async()=>{
 render(<CategoryAnalyticsReportPage/>);fireEvent.click(build());await finish(1);
 const reply=deferred<Response>();const original=fetchMock.getMockImplementation()!;
 fetchMock.mockImplementation((u:string,init?:RequestInit)=>String(u).includes('/details?')?reply.promise:original(u,init));
 fireEvent.click(screen.getByText('Категория1',{selector:'b'}));
 const dialog=screen.getByRole('dialog',{name:'Статистика категории: Категория1'});
 fireEvent.click(within(dialog).getByRole('button',{name:'Закрыть'}));
 expect((build() as HTMLButtonElement).disabled).toBe(true);
 await act(async()=>reply.resolve(json(fixture('/reports/category-analytics/a/details'))));
 expect(screen.queryByRole('dialog')).toBeNull();expect(screen.queryByText('ТОП товаров категории')).toBeNull();
 fireEvent.click(screen.getByText('Категория1',{selector:'b'}));await screen.findByText('ТОП товаров категории');
 expect(fetchMock.mock.calls.filter(([u])=>String(u).includes('/details?'))).toHaveLength(1);
});

it("product sales accepts both comparisons and sends the same selection to every chart", async () => {
  render(<ProductSalesReportPage />);
  await prepare("Товары");
  const previous = screen.getByRole("checkbox", { name: "Сравнить с предыдущим периодом" });
  const year = screen.getByRole("checkbox", { name: "Сравнить с прошлым годом" });
  fireEvent.click(year);
  fireEvent.click(previous);
  expect((previous as HTMLInputElement).checked).toBe(true);
  expect((year as HTMLInputElement).checked).toBe(true);
  expect(heavy).not.toHaveBeenCalled();
  fireEvent.click(build());
  await finish(5);
  for (const [, init] of heavy.mock.calls) {
    expect(JSON.parse(init.body)).toMatchObject({
      compare: true,
      comparison_mode: "previous_period",
      comparison_modes: ["previous_period", "previous_year"],
    });
  }
  expect(screen.queryByRole("button", { name: "Показать чеки" })).toBeNull();
  const chart = screen.getByRole("heading", { name: "Динамика продаж" }).closest("section")!;
  expect(within(chart).getByRole("button", { name: "График" }).getAttribute("aria-pressed")).toBe("true");
  fireEvent.click(previous);
  fireEvent.click(build());
  await finish(10);
  expect(JSON.parse(heavy.mock.calls[5][1].body)).toMatchObject({
    compare: true,
    comparison_mode: "previous_year",
    comparison_modes: ["previous_year"],
  });
});

it("product KPI cards show both selected comparisons and receipts are the last report section",async()=>{
  heavy.mockImplementation(async(path:string)=>{
    if(!path.startsWith('/reports/product-sales/summary'))return json(fixture(path));
    return json({...fixture(path),comparisons:{
      previous_period:{changes:{revenue:{absolute:1000,percent:50}}},
      previous_year:{changes:{revenue:{absolute:2000,percent:200}}},
    }});
  });
  const {container}=render(<ProductSalesReportPage/>);
  await prepare("Товары");
  fireEvent.click(screen.getByRole("checkbox",{name:"Сравнить с предыдущим периодом"}));
  fireEvent.click(screen.getByRole("checkbox",{name:"Сравнить с прошлым годом"}));
  fireEvent.click(build());
  await finish(5);
  const card=container.querySelector('.kpi')!;
  expect(within(card as HTMLElement).getByText(/Предыдущий период:/).textContent).toContain('50%');
  expect(within(card as HTMLElement).getByText(/Прошлый год:/).textContent).toContain('200%');
  const sections=container.querySelectorAll('.product-report > section');
  expect(sections[sections.length-1].classList.contains('product-receipts')).toBe(true);
});
