import { describe, expect, it } from "vitest";

import { filterQuery } from "./hooks";

describe("filterQuery", () => {
  it("leaves out empty filters and the first page", () => {
    expect(filterQuery({ q: "", speaker: " ", state: "", page: 1 })).toBe("");
    expect(filterQuery({ speaker: " Zelensky ", state: "shown", page: 2 })).toBe(
      "?speaker=Zelensky&state=shown&page=2",
    );
  });

  it("encodes the text the user typed", () => {
    expect(filterQuery({ q: "100% & more" })).toBe("?q=100%25+%26+more");
  });
});
