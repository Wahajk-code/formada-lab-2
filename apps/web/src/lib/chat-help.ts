/**
 * What the Discovery chat can do, in plain words, for the "How to use" window next to the chat box.
 * One place, so the window and the `/` menu say the same thing. Every example can be put into the
 * message box with one click.
 */

export type HelpCommand = {
  /** What to type, without the slash for a plain feature ("@"). */
  name: string;
  /** One plain sentence: what it does. */
  does: string;
  /** Something to type, as it would be written. */
  example: string;
  /** Whether the AI is asked (it takes a moment and costs a little), or it is done by code. */
  ai: boolean;
  /** An extra line: what to attach first, or what to expect. */
  note?: string;
};

export type HelpTurn = { who: "you" | "assistant"; text: string };
export type HelpExample = { title: string; why: string; turns: HelpTurn[] };

export type ChatHelpContent = { commands: HelpCommand[]; examples: HelpExample[]; tips: string[] };

export const DISCOVERY_HELP: ChatHelpContent = {
  commands: [
    {
      name: "@",
      does: "Attach a card, a line of a list, or a measured fact, so that “it” and “this” mean exactly that.",
      example: "Explain this in plain words: what it is, why it matters, and what I should check.",
      ai: true,
      note: "Click the @ beside any line, or type @ and pick from the list. What you attach stays in context until you remove it.",
    },
    {
      name: "/change",
      does: "Have the AI change what you attached, whatever it thinks of the change. You see every before and after first.",
      example: "/change make the severity medium",
      ai: true,
      note: "Attach the card first. A locked card it names is opened only after you confirm.",
    },
    {
      name: "/lock",
      does: "Lock what you attached, so no rerun or chat change can touch it.",
      example: "/lock",
      ai: false,
      note: "Done at once, with no AI. The reply says exactly what was locked.",
    },
    {
      name: "/unlock",
      does: "Open what you attached for changes. Everything is locked until you do.",
      example: "/unlock",
      ai: false,
    },
    {
      name: "/remove",
      does: "Take an attached relationship or link out of the guide. A rerun does not bring it back.",
      example: "/remove",
      ai: false,
      note: "Only relationships and links can be removed. Unlock them first.",
    },
    {
      name: "/check",
      does: "Run a short, read-only check on the customer's warehouse and put the answer in the chat.",
      example: "/check unmatched",
      ai: false,
      note: "Two checks: unmatched (sold items with no stock row, and how much they sell) and values TABLE.FIELD (the most common values of one field). It lists at most 20 values.",
    },
    {
      name: "/diff",
      does: "Say what changed since the previous scan: issues, coverage, measured dates, cross-checks.",
      example: "/diff",
      ai: false,
    },
    {
      name: "/note",
      does: "Save a decision once. Every later run and step is told it, and it shows under the instructions box.",
      example: "/note Stock rows before March are carried forward: ignore them.",
      ai: false,
      note: "You can remove it any time from the saved decisions list.",
    },
    {
      name: "/answer",
      does: "Answer one of the guide's questions yourself, on the client's behalf. It is kept with your name and told to the AI that maps the data.",
      example: "/answer The unmatched items are gift cards, services and drop-ship items.",
      ai: false,
      note: "Attach the question first with @. Talk it through with the assistant before you decide. You can also use “Answer it ourselves” on the question, or “Use as our answer” under a chat reply.",
    },
    {
      name: "/ask",
      does: "Send a question to the client. They answer in their own onboarding.",
      example: "/ask What are the sold items that have no stock row (services, gift cards, drop-ship)?",
      ai: false,
    },
  ],
  examples: [
    {
      title: "Find out how far to trust a number",
      why: "Ask, then measure, then record what you decided.",
      turns: [
        { who: "you", text: "Can stock and sales be joined by item? How much of the sales volume does that cover?" },
        { who: "assistant", text: "Partly. 45.7% of the sold items have a stock row, and they carry 83.6% of the invoiced units. The other 16.4% sit on items with no stock row, so weeks of cover will miss them." },
        { who: "you", text: "/check unmatched" },
        { who: "assistant", text: "984 of 1,812 items have no stock row; together they carry 16.4% of the volume. The biggest 20 are listed." },
        { who: "you", text: "/note Items with no stock row are left out of weeks of cover for now." },
        { who: "assistant", text: "Saved for every later run. It is told to the AI on every run of every step." },
      ],
    },
    {
      title: "Answer a question ourselves",
      why: "Work out the answer in the chat, then record it for the client. It is not left waiting on them.",
      turns: [
        { who: "you", text: "(attach the question “What are the sold items with no stock row?” with @)  What could these items be, given the item codes?" },
        { who: "assistant", text: "Many are long variant codes and short seasonal codes, which usually means bundles, gift sets and discontinued items. The data cannot prove it; the client confirms." },
        { who: "you", text: "/answer Bundles, gift sets and discontinued items. Leave them out of weeks of cover." },
        { who: "assistant", text: "Answered: What are the sold items with no stock row? It is kept with your name and told to the AI on the next run." },
      ],
    },
    {
      title: "Ask for something the data does not hold",
      why: "The assistant says so instead of guessing, and tells you who can answer.",
      turns: [
        { who: "you", text: "What is our gross margin by store?" },
        { who: "assistant", text: "The guide has no cost of goods sold on the sales lines, so margin cannot be computed yet. The client would need to add a cost field to the sales view. That is a question for them." },
        { who: "you", text: "/ask Can a cost of goods sold be added to the sales view?" },
        { who: "assistant", text: "Sent to the client. You can follow it in the Questions panel." },
      ],
    },
    {
      title: "Change a card",
      why: "Attach it, say what should change, check the before and after, then confirm.",
      turns: [
        { who: "you", text: "(attach the issue with @)  /change make the severity medium" },
        { who: "assistant", text: "I suggest 1 change. That card is locked: applying opens it once you confirm below. High → Medium." },
        { who: "you", text: "(tick “Open them for this change”, then Apply)" },
        { who: "assistant", text: "Applied 1 change. Review the card, and lock it again when you are happy." },
      ],
    },
  ],
  tips: [
    "Type / to see every command. Tab completes one, the arrow keys move.",
    "Enter sends. Shift and Enter start a new line.",
    "Edit any earlier message of yours: it asks again from there and hides what came after.",
    "Under an answer, “Ask the client” and “Save as note” turn it into a question or a saved decision.",
    "Click a name in a message or a source under an answer to jump to it on the page.",
    "“Clear it” hides the conversation. The record is kept, and so are saved decisions and your edits.",
  ],
};
