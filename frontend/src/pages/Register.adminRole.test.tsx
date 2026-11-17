/** @vitest-environment jsdom */

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";

import { Sidebar } from "../components/Sidebar";
import { getUser } from "../api/client";
import Register from "./Register";

const REGISTERED_ROLE = "ADMIN";

function AfterRegister() {
  return (
    <>
      <Sidebar user={getUser()} onLogout={() => undefined} />
      <h1>Learner diagnostic</h1>
    </>
  );
}

describe("Register admin role", () => {
  beforeEach(() => {
    localStorage.clear();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url =
          typeof input === "string"
            ? input
            : input instanceof Request
              ? input.url
              : String(input);
        if (url.includes("/api/v1/auth/register")) {
          return new Response(
            JSON.stringify({
              access_token: "register-access-token",
              refresh_token: "register-refresh-token",
              token_type: "bearer",
              org_id: "org-new-admin",
              role: REGISTERED_ROLE,
              is_demo: false,
              onboarding_complete: false,
              onboarding_step: 1,
              user: {
                name: "New Admin",
                email: "admin@new-org.example",
                role: REGISTERED_ROLE,
                entity: "org-new-admin",
                org_id: "org-new-admin",
                is_demo: false,
                onboarding_complete: false,
                onboarding_step: 1,
              },
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response("not found", { status: 404 });
      }),
    );
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    localStorage.clear();
  });

  it("shows admin navigation from the role stored at registration", async () => {
    const user = userEvent.setup();
    render(
      <MemoryRouter initialEntries={["/register"]}>
        <Routes>
          <Route path="/register" element={<Register />} />
          <Route path="/onboarding" element={<AfterRegister />} />
        </Routes>
      </MemoryRouter>,
    );

    await user.type(screen.getByLabelText("Company Name"), "New Org");
    await user.type(screen.getByLabelText("Full Name"), "New Admin");
    await user.type(screen.getByLabelText("Work Email"), "admin@new-org.example");
    await user.type(screen.getByLabelText("Password"), "long-enough-password");
    await user.type(screen.getByLabelText("Confirm Password"), "long-enough-password");
    await user.click(screen.getByRole("button", { name: /create account/i }));

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: /learner diagnostic/i })).toBeTruthy();
    });

    const stored = JSON.parse(localStorage.getItem("cortex_user") ?? "{}") as { role?: string };
    expect(stored.role).toBe(REGISTERED_ROLE);

    const sidebar = screen.getByRole("complementary", { name: "Primary navigation" });
    expect(sidebar.textContent).toContain("Admin");
    expect(sidebar.textContent).not.toContain("Viewer");
    expect(screen.getByRole("link", { name: "Team" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Instructor" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Settings" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Scenario studio" })).toBeTruthy();
  });
});
