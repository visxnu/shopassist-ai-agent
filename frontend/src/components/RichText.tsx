import { Fragment } from "react";

/** Renders model text with **bold** and "* " bullets as React elements.
 *  No dangerouslySetInnerHTML: model output can never inject HTML. */
export function RichText({ text }: { text: string }) {
  return (
    <>
      {text.split("\n").map((line, i) => {
        const bullet = /^\s*[*-]\s+/.test(line);
        const body = bullet ? line.replace(/^\s*[*-]\s+/, "") : line;
        const parts = body.split(/(\*\*[^*]+\*\*)/g).map((p, j) =>
          p.startsWith("**") && p.endsWith("**") ? <strong key={j}>{p.slice(2, -2)}</strong> : <Fragment key={j}>{p}</Fragment>,
        );
        return (
          <Fragment key={i}>
            {i > 0 && <br />}
            {bullet ? <span className="bullet">• {parts}</span> : parts}
          </Fragment>
        );
      })}
    </>
  );
}
