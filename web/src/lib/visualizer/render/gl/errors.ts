/** The errors of the WebGL parts, on their own so that the engine can tell them apart without loading WebGL code. */

export interface ShaderLine {
  line: number;
  message: string;
}

/** Shader text the graphics driver refused. `lines` count in the person's own code. */
export class ShaderError extends Error {
  constructor(
    readonly lines: ShaderLine[],
    readonly label: string,
  ) {
    super(lines[0] ? `Line ${lines[0].line}: ${lines[0].message}` : "The shader couldn’t be compiled.");
    this.name = "ShaderError";
  }
}

/** Something can't be shown here for a reason people should read. Never put an exception's own text into it. */
export class Refusal extends Error {
  constructor(message: string) {
    super(message);
    this.name = "Refusal";
  }
}

/** The context went away. Whoever sees this waits for the stage to start again. */
export class ContextLost extends Error {
  constructor() {
    super("The graphics context was lost.");
    this.name = "ContextLost";
  }
}

/** The scope was disposed while something was still loading. Nothing went wrong: whoever waited isn't needed any more. */
export class ScopeClosed extends Error {
  constructor() {
    super("closed");
    this.name = "ScopeClosed";
  }
}
