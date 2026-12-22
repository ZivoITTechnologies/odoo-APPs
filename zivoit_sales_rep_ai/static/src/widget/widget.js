const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;

async function post(url, params) {
    const response = await fetch(url, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ jsonrpc: "2.0", method: "call", params }),
    });
    const data = await response.json();
    if (data.error) {
        throw new Error("rpc");
    }
    return data.result;
}

function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) {
        key.startsWith("on") ? node.addEventListener(key.slice(2), value) : node.setAttribute(key, value);
    }
    node.append(...children);
    return node;
}

function start(root) {
    const { name, business, language } = root.dataset;
    let token = null, busy = false, voice = false, recognition = null;

    const log = el("div", { class: "zsw_log", "aria-live": "polite" });
    const chips = el("div", { class: "zsw_chips" });
    const input = el("input", { type: "text", maxlength: "1000", placeholder: "Type a message", "aria-label": "Type a message" });
    const mic = el("button", { type: "button", class: "zsw_mic", "aria-label": "Speak", title: "Speak", onclick: listen });
    mic.innerHTML = '<i class="fa fa-microphone" aria-hidden="true"></i>';
    const form = el("form", { class: "zsw_form", onsubmit: (ev) => { ev.preventDefault(); send(input.value); } },
        input, ...(Recognition ? [mic] : []), el("button", { type: "submit", class: "zsw_send" }, "Send"));
    const title = el("div", {}, el("b", {}, name), el("small", {}, `AI assistant at ${business}`));
    const panel = el("section", { class: "zsw_panel", role: "dialog", "aria-label": `Chat with ${name}`, hidden: "" },
        el("header", {}, title, el("button", { type: "button", class: "zsw_close", "aria-label": "Close chat", onclick: toggle }, "×")),
        log, chips, form,
        el("p", { class: "zsw_note" }, "You are talking to an AI. We save this chat so our team can follow up."
            + (Recognition ? " If you use the microphone, your browser's speech service turns it into text." : "")));
    const button = el("button", { type: "button", class: "zsw_button", "aria-expanded": "false", onclick: toggle }, `Ask ${name}`);
    root.append(panel, button);
    panel.addEventListener("keydown", (ev) => ev.key === "Escape" && toggle());

    function bubble(who, text) {
        const node = el("p", { class: `zsw_${who}` }, text);
        log.append(node);
        log.scrollTop = log.scrollHeight;
        return node;
    }

    function show(reply) {
        if (reply.error) {
            bubble("agent", reply.error);
            return;
        }
        bubble("agent", reply.text);
        chips.replaceChildren(...reply.chips.map((c) => el("button", { type: "button", onclick: () => send(c) }, c)));
        log.scrollTop = log.scrollHeight;
        if (voice && window.speechSynthesis) {
            const utterance = new SpeechSynthesisUtterance(reply.speak);
            utterance.lang = language;
            window.speechSynthesis.cancel();
            window.speechSynthesis.speak(utterance);
        }
    }

    async function toggle() {
        const opening = panel.hidden;
        panel.hidden = !opening;
        button.hidden = opening;
        button.setAttribute("aria-expanded", String(opening));
        if (!opening) {
            window.speechSynthesis?.cancel();
            recognition?.abort();
            button.focus();
            return;
        }
        input.focus();
        if (!token && !busy) {
            busy = true;
            try {
                const reply = await post("/sales_rep/chat/start", {});
                token = reply.token;
                show(reply);
            } catch {
                bubble("agent", "I can't connect right now. Please try again in a moment.");
            }
            busy = false;
        }
    }

    async function send(text, spoken = false) {
        text = text.trim();
        if (!text || busy || !token) {
            return;
        }
        busy = true;
        voice = spoken;
        input.value = "";
        chips.replaceChildren();
        bubble("me", text);
        const wait = bubble("agent zsw_wait", "…");
        try {
            const reply = await post("/sales_rep/chat/message", { token, text, spoken });
            wait.remove();
            show(reply);
        } catch {
            wait.remove();
            input.value = text;
            bubble("agent", "That didn't go through. Please send it again.");
        }
        busy = false;
    }

    function listen() {
        if (recognition) {
            recognition.stop();
            return;
        }
        window.speechSynthesis?.cancel();
        recognition = new Recognition();
        recognition.lang = language;
        let heard = "";
        recognition.onresult = (ev) => { heard = [...ev.results].map((r) => r[0].transcript).join(" "); };
        recognition.onerror = (ev) => {
            if (ev.error === "not-allowed") {
                bubble("agent", "Your browser is blocking the microphone. You can type instead.");
            }
        };
        recognition.onend = () => {
            mic.classList.remove("zsw_on");
            recognition = null;
            send(heard, true);
        };
        mic.classList.add("zsw_on");
        recognition.start();
    }
}

const boot = () => {
    const root = document.getElementById("zsr_widget");
    if (root && !root.childElementCount) {
        start(root);
    }
};
document.readyState === "loading" ? document.addEventListener("DOMContentLoaded", boot) : boot();
