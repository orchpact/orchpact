"""Observed model exchanges for canvas trials, retained alongside the immutable run."""

from dataclasses import dataclass
from psycopg.types.json import Jsonb


SCHEMA = """
CREATE TABLE IF NOT EXISTS orchpact_trial_model_traces (
    position bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id uuid NOT NULL REFERENCES orchpact_runs,
    call_id uuid UNIQUE REFERENCES orchpact_model_calls,
    workflow text NOT NULL,
    node text NOT NULL,
    local_prompt text,
    inputs jsonb NOT NULL,
    messages jsonb,
    assistant_content bytea,
    output jsonb,
    error text,
    CHECK ((output IS NULL) <> (error IS NULL)),
    CHECK ((call_id IS NULL AND local_prompt IS NOT NULL AND messages IS NULL AND assistant_content IS NULL)
        OR (call_id IS NOT NULL AND local_prompt IS NULL AND messages IS NOT NULL AND assistant_content IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS orchpact_trial_trace_order ON orchpact_trial_model_traces (run_id, position);
CREATE OR REPLACE FUNCTION orchpact_check_trial_trace() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM orchpact_runs WHERE run_id=NEW.run_id AND release_id IS NULL)
       OR (NEW.call_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM orchpact_model_calls
                      WHERE call_id=NEW.call_id AND run_id=NEW.run_id AND completed)) THEN
        RAISE EXCEPTION 'trace must belong to the same trial and completed call';
    END IF;
    RETURN NEW;
END
$$;
CREATE OR REPLACE TRIGGER orchpact_check_trial_trace BEFORE INSERT ON orchpact_trial_model_traces
    FOR EACH ROW EXECUTE FUNCTION orchpact_check_trial_trace();
CREATE OR REPLACE TRIGGER orchpact_frozen_trial_trace BEFORE UPDATE OR DELETE ON orchpact_trial_model_traces
    FOR EACH ROW EXECUTE FUNCTION orchpact_refuse_update();
"""


@dataclass
class RemoteExchange:
    run_id: str
    workflow: str
    node: str
    inputs: dict
    messages: list | None = None
    content: str | None = None

    def observe(self, messages, content):
        # Only the request messages and assistant text cross this boundary. Never copy HTTP headers.
        self.messages, self.content = messages, content

    def save(self, conn, call_id, value, failure_code):
        if self.content is None:
            return
        conn.execute("""
            INSERT INTO orchpact_trial_model_traces
                (run_id, call_id, workflow, node, inputs, messages, assistant_content, output, error)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
        """, (self.run_id, call_id, self.workflow, self.node, Jsonb(self.inputs), Jsonb(self.messages),
              self.content.encode("utf-8", errors="surrogatepass"),
              Jsonb(value) if failure_code is None else None, value if failure_code else None))


def record_offline(conn, run_id, workflow, node, prompt, inputs, output):
    conn.execute("""
        INSERT INTO orchpact_trial_model_traces (run_id, workflow, node, local_prompt, inputs, output)
        VALUES (%s,%s,%s,%s,%s,%s)
    """, (run_id, workflow, node, prompt, Jsonb(inputs), Jsonb(output)))


def node_calls(conn, run_id, workflow, node):
    rows = conn.execute("""
        SELECT t.workflow, t.node, n.sequence, t.messages, t.local_prompt, t.inputs, t.assistant_content,
               t.output, t.error
        FROM (
            SELECT position, row_number() OVER (ORDER BY position) AS sequence, workflow, node
            FROM orchpact_trial_model_traces WHERE run_id=%s
        ) n JOIN orchpact_trial_model_traces t USING (position)
        WHERE n.workflow=%s AND n.node=%s ORDER BY n.sequence
    """, (run_id, workflow, node)).fetchall()
    for row in rows:
        messages = row["messages"]
        local_prompt = row.pop("local_prompt")
        content = row.pop("assistant_content")
        row["source"] = "workspace_model" if messages is not None else "offline"
        row["prompt"] = messages[0]["content"] if messages is not None else local_prompt
        row["raw_response"] = bytes(content).decode("utf-8", errors="surrogatepass") if content is not None else None
        row["status"] = "invalid" if row["error"] is not None else "succeeded"
    return rows
