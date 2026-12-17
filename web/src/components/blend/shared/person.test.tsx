import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { isNameless, People, Person, personColorClass, personLabel } from "./person";

const ANA = { member_id: "11111111-0000-4000-8000-000000000001", name: "Ana Lima", color: 2, you: false };
const ME = { member_id: "11111111-0000-4000-8000-000000000002", name: "You", color: 0, you: true };
const NAMELESS_A = { member_id: null, name: "A participant", color: null, you: false };
const ANONYMOUS_MEMBER = { member_id: "11111111-0000-4000-8000-000000000003", name: "Participant", color: null, you: false, anonymous: true };

describe("Person", () => {
  it("shows initials in the person's color beside the name", () => {
    render(<Person person={ANA} />);
    const disc = screen.getByTestId("blend-person-disc");
    expect(disc).toHaveTextContent("AL");
    expect(disc).toHaveAttribute("aria-hidden");
    expect(disc.className).toContain("ring-chart-3");
    expect(screen.getByTestId("blend-person")).toHaveTextContent("Ana Lima");
  });

  it("says You for the person asking", () => {
    render(<Person person={{ ...ME, name: "Zoey" }} />);
    expect(screen.getByTestId("blend-person")).toHaveTextContent(/^You$/);
    expect(personLabel(ME)).toBe("You");
  });

  it("shows nothing that tells two nameless people apart or ties them to anything", () => {
    const { container } = render(
      <People
        people={[NAMELESS_A, ANONYMOUS_MEMBER, { ...ANONYMOUS_MEMBER, member_id: "11111111-0000-4000-8000-000000000004", color: 5 }, { name: "", color: 4, you: false }]}
        label="Who likes this"
      />,
    );
    const people = within(screen.getByRole("list", { name: "Who likes this" })).getAllByRole("listitem");
    expect(people.map((p) => p.textContent)).toEqual(["A participant", "Participant", "Participant", "Participant"]);
    for (const disc of screen.getAllByTestId("blend-person-disc")) {
      expect(disc).toHaveAttribute("data-nameless", "true");
      expect(disc.className).not.toMatch(/chart/);
      expect(disc.textContent).toBe("");
    }
    // no id of anybody anywhere in the page
    expect(container.innerHTML).not.toMatch(/11111111-/);
    expect(isNameless(ANONYMOUS_MEMBER)).toBe(true);
    expect(isNameless(ANA)).toBe(false);
    expect(isNameless({ name: "Ben", color: 1, you: false })).toBe(false); // a face without an id is still named
  });

  it("keeps the name for screen readers when only the disc is shown", () => {
    render(<Person person={ANA} hideName suffix="(guest)" />);
    expect(screen.getByTestId("blend-person")).toHaveAttribute("title", "Ana Lima (guest)");
    expect(screen.getByText("Ana Lima (guest)")).toHaveClass("sr-only");
  });

  it("maps the twelve colors onto the theme's chart tokens", () => {
    expect(personColorClass(0)).toContain("chart-1");
    expect(personColorClass(11)).toContain("chart-2");
    expect(personColorClass(null)).toBeNull();
    expect(personColorClass(-1)).toBeNull();
  });
});

describe("People", () => {
  it("shows a few and counts the others", () => {
    const many = Array.from({ length: 7 }, (_, i) => ({ member_id: `m${i}`, name: `Person ${i}`, color: i, you: false }));
    render(<People people={many} max={3} others={2} label="Participants" />);
    expect(within(screen.getByRole("list", { name: "Participants" })).getAllByRole("listitem")).toHaveLength(3);
    expect(screen.getByTestId("blend-people")).toHaveTextContent("and 6 others");
  });

  it("says one other, counts people nobody is named for, and is empty without anyone", () => {
    const { rerender } = render(<People people={[ANA]} others={1} />);
    expect(screen.getByTestId("blend-people")).toHaveTextContent("Ana Lima");
    expect(screen.getByTestId("blend-people")).toHaveTextContent("and 1 other");
    expect(screen.getByTestId("blend-people")).not.toHaveTextContent("others");
    rerender(<People people={[]} others={4} />);
    expect(screen.getByTestId("blend-people")).toHaveTextContent(/^4 people$/);
    rerender(<People people={[]} others={null} />);
    expect(screen.queryByTestId("blend-people")).toBeNull();
  });
});
