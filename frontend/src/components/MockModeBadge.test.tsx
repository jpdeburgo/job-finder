import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { MockBadge } from "./MockModeBadge";

describe("MockBadge", () => {
  it("says the dashboard is in mock mode, and what that means on hover", () => {
    render(<MockBadge />);
    const badge = screen.getByText("Mock mode");
    expect(badge).toHaveAttribute("title", expect.stringContaining("backend/mock_state/outbox/"));
    expect(badge.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
  });
});
