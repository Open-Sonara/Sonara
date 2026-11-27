import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { FormAlert } from "./form-alert";

describe("FormAlert", () => {
  it("renders nothing when every child is empty", () => {
    const empty: string | null = null;
    const { container } = render(
      <FormAlert>
        {empty}
        {false}
      </FormAlert>,
    );
    expect(container).toBeEmptyDOMElement();
  });

  it("announces a message", () => {
    render(<FormAlert>That username or password isn’t right.</FormAlert>);
    expect(screen.getByRole("alert")).toHaveTextContent("That username or password isn’t right.");
  });
});
