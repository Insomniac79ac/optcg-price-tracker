import { readFileSync } from "node:fs";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("next-auth/react", () => ({ useSession: () => ({ data: null, status: "unauthenticated" }), signIn: vi.fn(), signOut: vi.fn() }));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/cards",
  useSearchParams: () => new URLSearchParams("sort=name&rarity=SR"),
  useParams: () => ({ id: "1" }),
}));
vi.mock("@/components/AppHeader", () => ({ AppHeader: () => null }));
const { fetchPrint, fetchPrintCatalogue } = vi.hoisted(() => ({ fetchPrint: vi.fn(), fetchPrintCatalogue: vi.fn() }));
vi.mock("@/lib/prints", async () => ({ ...await vi.importActual<typeof import("@/lib/prints")>("@/lib/prints"), fetchPrint, fetchPrintCatalogue }));
vi.mock("@/lib/releases", async () => ({ ...await vi.importActual<typeof import("@/lib/releases")>("@/lib/releases"), fetchReleases: vi.fn(async () => ({ items: [] })) }));

import { PrintCardTile } from "@/components/ui/PrintCardTile";
import { PrintCatalogueToolbar } from "@/components/ui/PrintCatalogueToolbar";
import { clearPrintFilters, EMPTY_PRINT_FILTERS } from "@/lib/catalogueState";
import { toPrintUiModel, type PrintCatalogueItem } from "@/lib/prints";
import { catalogueFixture, printFixture, source } from "@/lib/publicDiscoveryFixtures";
import HomePage from "./HomeClient";
import CardsPage from "./cards/CardsClient";
import PrintPage from "./prints/[id]/PrintClient";

const desktopMatchMedia = window.matchMedia;
const stubNarrowScreen = () => {
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({ matches: query.includes("max-width"), addEventListener: vi.fn(), removeEventListener: vi.fn() }));
};
beforeEach(() => {
  vi.stubGlobal("IntersectionObserver", class { observe() {} disconnect() {} unobserve() {} });
  vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  fetchPrintCatalogue.mockReset().mockResolvedValue(catalogueFixture([printFixture(1), printFixture(2), printFixture(3)]));
  fetchPrint.mockReset();
  stubNarrowScreen();
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  HTMLDialogElement.prototype.close = function () { this.open = false; };
});
afterEach(() => { window.matchMedia = desktopMatchMedia; vi.unstubAllGlobals(); vi.restoreAllMocks(); });

function withPrices(values: [string, number][], index: number | null, extra: Partial<PrintCatalogueItem["market_index"]> = {}, overrides: Partial<PrintCatalogueItem> = {}) {
  const item = printFixture(1, overrides);
  return { ...item, market_index: { ...item.market_index, index_value_jpy: index, source_count: values.length, coverage_status: values.length > 1 ? "full" as const : values.length ? "limited" as const : "none" as const, source_values: values.map(([name, value]) => source(name, value)), ...extra } };
}
const detail = (item: PrintCatalogueItem) => ({ ...item, colors: null, artwork_key: null, siblings: [] });

describe("search on narrow screens", () => {
  it("does not hide the catalogue search form in the stylesheet", () => {
    const css = readFileSync("src/app/cards/CardsAtlas.module.css", "utf8");
    expect(css).not.toMatch(/\.searchForm\s*\{[^}]*display:\s*none/);
  });
});

describe("sort in the Filters sheet", () => {
  const filters = { ...EMPTY_PRINT_FILTERS, sort: "index_asc" as const, rarities: ["SR"], q: "Kaido" };
  const facets = { treatments: [], rarities: ["SR"], languages: [], verification_statuses: [] };

  it("keeps only the sort when filters are cleared", () => {
    expect(clearPrintFilters(filters)).toEqual({ ...EMPTY_PRINT_FILTERS, sort: "index_asc" });
  });
  it("offers sort inside the sheet and keeps it through Clear all", () => {
    const onChange = vi.fn();
    render(<PrintCatalogueToolbar filters={filters} facets={facets} releases={[]} onChange={onChange} />);
    fireEvent.click(screen.getByRole("button", { name: /^Filters/ }));
    const sheet = screen.getByRole("dialog", { name: "Filters" });
    fireEvent.change(within(sheet).getByRole("combobox", { name: "Sort" }), { target: { value: "name" } });
    fireEvent.click(within(sheet).getByRole("button", { name: "Clear all" }));
    expect(within(sheet).getByRole("combobox", { name: "Sort" })).toHaveValue("name");
    fireEvent.click(within(sheet).getByRole("button", { name: "Apply filters" }));
    expect(onChange).toHaveBeenCalledExactlyOnceWith({ ...EMPTY_PRINT_FILTERS, sort: "name" });
  });
  it("keeps the sort when the active filter row is cleared", async () => {
    const pushState = vi.spyOn(window.history, "pushState").mockImplementation(() => {});
    render(<CardsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Clear all" }));
    expect(pushState).toHaveBeenLastCalledWith(null, "", "/cards?sort=name");
  });
});

describe("price under the name on the print page", () => {
  const compact = async (item: PrintCatalogueItem) => {
    fetchPrint.mockResolvedValue(detail(item));
    render(<PrintPage />);
    const price = await screen.findByTestId("compact-price");
    expect(screen.getByRole("heading", { level: 1 }).parentElement).toContainElement(price);
    return price;
  };

  it("shows a priced print", async () => {
    expect(await compact(withPrices([["yuyutei", 1200], ["snkrdunk", 1400]], 1300))).toHaveTextContent("￥1,300");
  });
  it("shows no figure when sources disagree", async () => {
    const price = await compact(withPrices([["yuyutei", 300], ["snkrdunk", 1500]], 900, { sources_disagree: true }));
    expect(price).toHaveTextContent("Sources disagree");
    expect(price.textContent).not.toMatch(/￥/);
  });
  it("states that no price is available instead of showing zero", async () => {
    const price = await compact(withPrices([], null));
    expect(price).toHaveTextContent("Index unavailable");
    expect(price.textContent).not.toMatch(/￥/);
  });
  it("is left out on wide screens", async () => {
    window.matchMedia = desktopMatchMedia;
    fetchPrint.mockResolvedValue(detail(withPrices([["yuyutei", 500]], 500)));
    render(<PrintPage />);
    await screen.findByRole("heading", { level: 1 });
    expect(screen.queryByTestId("compact-price")).toBeNull();
  });
  it("leads with code and rarity when there is no English name", async () => {
    await compact(withPrices([], null, {}, { name_en: null, name_jp: "ルフィ", card_code: "ST38-001" }));
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("ST38-001 · Super Rare");
    expect(screen.getByRole("heading", { level: 1 }).nextElementSibling).toHaveTextContent("ルフィ");
  });
});

describe("tile without an English name", () => {
  it("leads with code and rarity, with the Japanese name underneath", () => {
    render(<PrintCardTile print={toPrintUiModel(printFixture(1, { name_en: null, name_jp: "ルフィ", card_code: "ST38-001" }))} />);
    const title = screen.getByText("ST38-001 · Super Rare");
    expect(title.nextElementSibling).toHaveTextContent("ルフィ");
    expect(title.nextElementSibling).toHaveAttribute("lang", "ja");
    expect(screen.getByRole("link").getAttribute("aria-label")).toMatch(/^ST38-001, Super Rare, ルフィ/);
  });
  it("keeps the English name first when there is one", () => {
    render(<PrintCardTile print={toPrintUiModel(printFixture(1, { name_jp: "ルフィ" }))} />);
    expect(screen.getByText("Print 1").nextElementSibling).toHaveTextContent("ルフィ");
  });
});

describe("home hero on narrow screens", () => {
  it("shows one set of featured art in a strip and one See prices control", async () => {
    render(<HomePage />);
    const strip = await screen.findByRole("group", { name: "Featured card art" });
    expect((await within(strip).findAllByRole("link", { name: /^Preview/ })).length).toBeGreaterThan(0);
    expect(screen.getAllByRole("link", { name: /^Preview/ })).toHaveLength(within(strip).getAllByRole("link").length);
    expect(screen.getByRole("heading", { level: 1 }).nextElementSibling).toBe(strip);
    expect(screen.queryByRole("link", { name: "See prices" })).toBeNull();
    expect(screen.getByRole("button", { name: "See prices" })).toBeInTheDocument();
    expect(screen.getByRole("searchbox")).toBeInTheDocument();
  });
});
