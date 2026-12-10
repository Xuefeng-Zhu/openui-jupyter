"""Local Chat Completions fixtures for the notebook recording."""

import json
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

DASHBOARD_PROMPT = (
    "Build a fulfillment dashboard with KPI cards, a daily shipments chart, "
    "and a hub table."
)
CHAT_PROMPT = "Summarize tomorrow's Reno pickup."
FOLLOW_UP = "Show the shift checklist"

# Each group starts with a brief model-style pause. Small SSE deltas within
# the group let the normal streaming parser and renderer build the widgets.
DASHBOARD = (
    (0.55, '''root = Stack([title, metrics, detail], "column", "l")
title = CardHeader("Fulfillment dashboard", "Weekly operations · Dec 7–11")
metrics = OverviewCardBlock([shipped, onTime, backlog], "grid")
shipped = OverviewCardItem("shipped", Text("text", "Orders shipped"), MetricIndicatorInline("1,284"))
onTime = OverviewCardItem("on-time", Text("text", "On-time delivery"), MetricIndicatorInline("97.4%"))
backlog = OverviewCardItem("backlog", Text("text", "Open backlog"), MetricIndicatorInline("42"))
'''),
    (2.0, '''detail = Stack([trend, breakdown], "row", "l", "stretch")
trend = Card([InlineHeader("Daily shipments"), chart])
days = ["Mon", "Tue", "Wed", "Thu", "Fri"]
volume = Series("Orders", [198, 221, 248, 287, 330])
chart = BarChart(days, [volume], "grouped", "Day", "Orders", 245)
'''),
    (2.4, '''hubs = Col("Hub", ["Oakland", "Reno", "Portland"])
orders = Col("Orders", [512, 428, 344], "number")
breakdown = Card([InlineHeader("Shipments by hub"), Table([hubs, orders])])
'''),
)

BRIEF = f'''root = Stack([brief, followUp], "column", "s")
brief = Card([CardHeader("Reno pickup", "08:00 tomorrow"), TextContent("Confirm capacity by 07:30.")])
followUp = Buttons([Button("{FOLLOW_UP}", @ToAssistant("{FOLLOW_UP}"))])
'''
CHECKLIST = '''root = Card([CardHeader("Next-shift checklist"), tasks])
tasks = TextContent("1. 07:30 · Confirm Reno capacity.\\n2. 07:45 · Print the manifest.\\n3. 08:00 · Meet the carrier.")
'''

FORM = '''root = Card([CardHeader("Shift handoff"), form])
form = Form("handoff", Buttons([submit]), [field])
submit = Button("Save note", @Run(save))
field = FormControl("Handoff note", note)
note = Input("note", "Enter a handoff note", "text", {required: true}, $note)
$note = ""
save = Mutation("save_note", {note: $note})
'''

QUERY = '''root = Stack([selector, results], "column", "l")
selector = FormControl("Region", region)
region = Select("region", [pacific, mountain], null, null, $region)
pacific = SelectItem("Pacific", "Pacific")
mountain = SelectItem("Mountain", "Mountain")
$region = "Pacific"
data = Query("query_shipments", {where: {region: $region}, columns: ["hub", "orders"]}, {rows: []})
results = Stack([plot, summary], "row", "l", "stretch")
plot = Card([InlineHeader("Orders by hub"), chart])
chart = BarChart(data.rows.hub, [Series("Orders", data.rows.orders)], "grouped", null, "Orders", 265)
summary = Card([InlineHeader("Matching rows"), table])
table = Table([Col("Hub", data.rows.hub), Col("Orders", data.rows.orders, "number")])
'''


class ReplayHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        history = request["messages"]
        message = history[-1]["content"].strip()
        if self.path != "/v1/chat/completions" or not request["stream"]:
            self.send_error(400, "Expected a streaming Chat Completions request")
            return
        if message == DASHBOARD_PROMPT:
            groups = DASHBOARD
        elif message == CHAT_PROMPT:
            groups = ((0.35, BRIEF),)
        elif (
            message.splitlines()[0] == FOLLOW_UP
            and history[-2] == {"role": "assistant", "content": BRIEF.strip()}
            and history[-3] == {"role": "user", "content": CHAT_PROMPT}
        ):
            groups = ((0.45, CHECKLIST),)
        else:
            self.send_error(400, "No replay for this conversation")
            return

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for pause, source in groups:
            time.sleep(pause)
            tokens = re.findall(r"\s+|\w+|[^\w\s]", source)
            for index in range(0, len(tokens), 9):
                delta = "".join(tokens[index : index + 9])
                event = {"choices": [{"index": 0, "delta": {"content": delta}}]}
                self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
                self.wfile.flush()
                time.sleep(0.10)
        self.wfile.write(b"data: [DONE]\n\n")


def start_replay():
    server = ThreadingHTTPServer(("127.0.0.1", 0), ReplayHandler)
    Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}/v1"
