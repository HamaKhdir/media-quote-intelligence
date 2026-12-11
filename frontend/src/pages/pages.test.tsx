import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { evaluation, overview, quote, quoteDetail, quotePage, SCRIPT } from "../test/fixtures";
import { mockApi, renderAt } from "../test/render";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("overview", () => {
  it("shows the totals, the budget and the latest report", async () => {
    mockApi({ "/api/overview": overview });
    renderAt("/");
    expect(await screen.findAllByText("775")).toHaveLength(2); // the tile and the breakdown
    expect(screen.getByText("of the $1.00 daily budget")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /7 Dec 2026/ })).toHaveAttribute("href", "/reports/daily/2026-12-07");
    expect(screen.getByRole("img", { name: "Quotes published: 6 in 2 days" })).toBeInTheDocument();
  });
});

describe("quotes", () => {
  it("shows stored text as text, never as markup", async () => {
    mockApi({ "/api/quotes": quotePage([quote({ text: SCRIPT })]) });
    const { container } = renderAt("/quotes");
    expect(await screen.findByText(SCRIPT, { exact: false })).toBeInTheDocument();
    expect(container.querySelector("script")).toBeNull();
  });

  it("searches through the address, so a search can be shared", async () => {
    const fetchMock = mockApi({
      "/api/quotes": quotePage([quote()]),
      "/api/quotes?speaker=Zelensky&state=shown": quotePage([quote({ id: 8 })], { csv_url: "/quotes.csv?speaker=Zelensky&state=shown" }),
    });
    renderAt("/quotes");
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Speaker contains"), "Zelensky");
    await user.selectOptions(screen.getByLabelText("State"), "shown");
    await user.click(screen.getByRole("button", { name: "Search" }));
    expect(await screen.findByRole("link", { name: /Q8/ })).toHaveAttribute("href", "/quotes/8");
    expect(fetchMock).toHaveBeenCalledWith("/api/quotes?speaker=Zelensky&state=shown", expect.anything());
    expect(screen.getByRole("link", { name: /Download CSV/ })).toHaveAttribute(
      "href",
      "/quotes.csv?speaker=Zelensky&state=shown",
    );
  });

  it("links each quote to its article in a new tab that cannot reach back", async () => {
    mockApi({ "/api/quotes": quotePage([quote()]) });
    renderAt("/quotes");
    const link = await screen.findByRole("link", { name: "Zelensky speaks" });
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
  });
});

describe("audit trail", () => {
  it("lists the checks in order and explains why a quote is hidden", async () => {
    mockApi({
      "/api/quotes/7": quoteDetail({ state: "superseded", newer: quote({ id: 65 }) }),
    });
    renderAt("/quotes/7");
    expect(await screen.findByText("3/3 passed")).toBeInTheDocument();
    const names = screen.getAllByText(/^V\d+$/).map((el) => el.textContent);
    expect(names).toEqual(["V1", "V2", "V10"]);
    expect(screen.getByText(/made this claim out of date/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Q65" })).toHaveAttribute("href", "/quotes/65");
  });

  it("says so when a quote does not exist", async () => {
    mockApi({});
    renderAt("/quotes/999");
    expect(await screen.findByRole("alert")).toHaveTextContent("Not found");
  });
});

describe("evaluation", () => {
  it("shows weighted rates with their bounds and the labellers' kappa", async () => {
    mockApi({ "/api/evaluation": evaluation });
    renderAt("/evaluation");
    const card = (await screen.findByText("Passages")).closest("section");
    if (!card) throw new Error("no card");
    const scope = within(card);
    expect(scope.getByText("65%")).toBeInTheDocument();
    expect(scope.getByText("bounds 48%–79%")).toBeInTheDocument();
    expect(scope.getByText("moderate")).toBeInTheDocument();
  });
});

describe("routing", () => {
  it("shows a page for unknown addresses", async () => {
    mockApi({});
    renderAt("/nowhere");
    expect(await screen.findByText("Page not found")).toBeInTheDocument();
  });
});
