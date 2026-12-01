import { cleanup, render } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { QueryCard } from "./components/QueryCard";

afterEach(cleanup);

describe("the query card", () => {
  it("renders while a filter's operator is still streaming in", () => {
    const { container } = render(
      <QueryCard status="inProgress" parameters={{ metrics: ["m"], filters: [{ field: "PERIODE.periodetype" }], dimensions: [{}] }} />,
    );
    expect(container.textContent).toContain("WHERE PERIODE.periodetype");
  });

  it("spells every underscore of an operator as a space", () => {
    const { container } = render(<QueryCard status="complete" parameters={{ filters: [{ field: "X.y", op: "is_not_null" }] }} />);
    expect(container.textContent).toContain("WHERE X.y is not null");
  });
});
