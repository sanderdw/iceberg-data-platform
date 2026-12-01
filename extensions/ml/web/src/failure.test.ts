import { describe, expect, it } from "vitest";
import { readable } from "./failure";

describe("readable", () => {
  it("keeps the sentence of a RUN_ERROR", () => {
    expect(readable("The LLM provider refused the request.")).toBe("The LLM provider refused the request.");
  });
  it("takes the error out of an HTTP error's JSON body", () => {
    expect(readable('HTTP 503: {"error":"The chat runtime is unavailable. Try again shortly.","code":"runtime_unavailable"}'))
      .toBe("The chat runtime is unavailable. Try again shortly.");
  });
  it("never shows a bare status or an empty message", () => {
    for (const message of ["HTTP 500: <html>oops</html>", ""])
      expect(readable(message)).toMatch(/^The agent stopped on an error/);
  });
  it("says when the connection is lost", () => {
    expect(readable("Failed to fetch")).toMatch(/cannot reach Machine Learning/);
  });
});
