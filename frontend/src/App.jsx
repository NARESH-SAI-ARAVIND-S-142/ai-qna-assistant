import { useEffect, useMemo, useState } from "react";
import axios from "axios";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

const API_BASE = "http://127.0.0.1:8000";

function App() {
  const [question, setQuestion] = useState("");
  const [messages, setMessages] = useState([]);
  const [sessions, setSessions] = useState([]);
  const [activeSession, setActiveSession] = useState(null);
  const [sessionName, setSessionName] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [darkMode, setDarkMode] = useState(() => localStorage.getItem("darkMode") === "true");
  const [token, setToken] = useState(() => localStorage.getItem("ai_qna_token") || "");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [statusMessage, setStatusMessage] = useState("");
  const [streaming, setStreaming] = useState(true);

  const authHeaders = useMemo(
    () => (token ? { Authorization: `Bearer ${token}` } : {}),
    [token]
  );

  useEffect(() => {
    document.body.classList.toggle("dark-mode", darkMode);
    localStorage.setItem("darkMode", darkMode ? "true" : "false");
  }, [darkMode]);

  useEffect(() => {
    if (token) {
      fetchSessions();
    }
  }, [token]);

  const fetchSessions = async () => {
    try {
      const res = await axios.get(`${API_BASE}/sessions`, { headers: authHeaders });
      setSessions(res.data.sessions);
    } catch (err) {
      console.error(err);
    }
  };

  const handleCreateSession = async () => {
    if (!sessionName.trim()) return;
    try {
      const res = await axios.post(
        `${API_BASE}/sessions`,
        { name: sessionName },
        { headers: authHeaders }
      );
      setSessions([res.data, ...sessions]);
      setSessionName("");
      setActiveSession(res.data);
      setMessages([]);
    } catch (err) {
      setError(err.response?.data?.detail || "Unable to create session.");
    }
  };

  const handleSelectSession = async (session) => {
    setActiveSession(session);
    setError("");
    try {
      const res = await axios.get(`${API_BASE}/sessions/${session.id}`, { headers: authHeaders });
      setMessages(res.data.messages);
    } catch (err) {
      setError("Could not load chat history.");
    }
  };

  const handleAuth = async (mode) => {
    if (!username.trim() || !password.trim()) {
      setStatusMessage("Enter username and password.");
      return;
    }
    setStatusMessage("");
    try {
      const route = mode === "login" ? "/login" : "/register";
      const res = await axios.post(`${API_BASE}${route}`, { username, password });
      setToken(res.data.token);
      localStorage.setItem("ai_qna_token", res.data.token);
      setStatusMessage(`Welcome, ${res.data.username}!`);
      fetchSessions();
    } catch (err) {
      setStatusMessage(err.response?.data?.detail || "Authentication failed.");
    }
  };

  const handleLogout = () => {
    setToken("");
    localStorage.removeItem("ai_qna_token");
    setSessions([]);
    setActiveSession(null);
    setMessages([]);
    setStatusMessage("Logged out.");
  };

  const appendMessage = (role, content) => {
    setMessages((current) => [...current, { role, content, created_at: new Date().toISOString() }]);
  };

  const askAI = async () => {
    if (!question.trim()) return;

    setLoading(true);
    setError("");
    appendMessage("user", question.trim());
    const currentQuestion = question.trim();
    setQuestion("");

    if (streaming) {
      askAIStream(currentQuestion);
      return;
    }

    try {
      const res = await axios.post(
        `${API_BASE}/ask`,
        { question: currentQuestion, session_id: activeSession?.id },
        { headers: authHeaders }
      );
      appendMessage("assistant", res.data.response);
    } catch (err) {
      setError(err.response?.data?.detail || "Something went wrong.");
    } finally {
      setLoading(false);
    }
  };

  const askAIStream = (questionText) => {
    const query = new URLSearchParams({ question: questionText });
    if (activeSession?.id) {
      query.append("session_id", activeSession.id);
    }
    const eventSource = new EventSource(`${API_BASE}/ask-stream?${query.toString()}`);
    let accumulated = "";

    eventSource.onopen = () => {
      setLoading(true);
      setError("");
    };

    eventSource.onmessage = (event) => {
      if (event.data === "[DONE]") {
        appendMessage("assistant", accumulated);
        eventSource.close();
        setLoading(false);
        return;
      }

      try {
        const payload = JSON.parse(event.data);
        accumulated += payload.delta;
        setMessages((current) => {
          const updated = [...current];
          if (updated.length > 0 && updated[updated.length - 1].role === "assistant") {
            updated[updated.length - 1].content = accumulated;
          } else {
            updated.push({ role: "assistant", content: accumulated, created_at: new Date().toISOString() });
          }
          return updated;
        });
      } catch (err) {
        console.error(err);
      }
    };

    eventSource.onerror = () => {
      setError("Streaming connection failed.");
      eventSource.close();
      setLoading(false);
    };
  };

  const handleFileUpload = async (event) => {
    const file = event.target.files?.[0];
    if (!file) return;

    const form = new FormData();
    form.append("file", file);
    if (activeSession?.id) {
      form.append("session_id", activeSession.id);
    }

    try {
      const res = await axios.post(`${API_BASE}/upload-pdf`, form, {
        headers: { ...authHeaders, "Content-Type": "multipart/form-data" },
      });
      setStatusMessage(`Uploaded ${res.data.title}. ${res.data.chunks} chunks stored.`);
    } catch (err) {
      setError(err.response?.data?.detail || "Upload failed.");
    }
  };

  return (
    <div className="app-shell">
      <header className="top-bar">
        <div>
          <h1>AI Q&A Assistant</h1>
          <p className="subtitle">Modern chat UI with history, markdown responses, dark mode, and streaming.</p>
        </div>
        <div className="top-actions">
          <button onClick={() => setDarkMode((value) => !value)}>
            {darkMode ? "Light Mode" : "Dark Mode"}
          </button>
          <button onClick={() => setStreaming((value) => !value)}>
            Streaming: {streaming ? "On" : "Off"}
          </button>
        </div>
      </header>

      <main className="layout">
        <aside className="sidebar">
          <section className="card">
            <h2>Authentication</h2>
            {token ? (
              <>
                <p>Signed in as <strong>{username || "user"}</strong>.</p>
                <button className="secondary" onClick={handleLogout}>Logout</button>
              </>
            ) : (
              <>
                <input
                  type="text"
                  placeholder="Username"
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                />
                <input
                  type="password"
                  placeholder="Password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                />
                <div className="button-row">
                  <button onClick={() => handleAuth("login")}>Login</button>
                  <button className="secondary" onClick={() => handleAuth("register")}>Register</button>
                </div>
                {statusMessage && <p className="status">{statusMessage}</p>}
              </>
            )}
          </section>

          <section className="card">
            <h2>Sessions</h2>
            <input
              type="text"
              placeholder="New session name"
              value={sessionName}
              onChange={(e) => setSessionName(e.target.value)}
            />
            <button onClick={handleCreateSession} disabled={!token}>Create</button>
            <div className="sessions-list">
              {sessions.map((session) => (
                <button
                  key={session.id}
                  className={session.id === activeSession?.id ? "active" : ""}
                  onClick={() => handleSelectSession(session)}
                >
                  {session.name}
                </button>
              ))}
              {!sessions.length && <p className="hint">Create a session after login.</p>}
            </div>
          </section>

          <section className="card">
            <h2>Upload PDF</h2>
            <input type="file" accept="application/pdf" onChange={handleFileUpload} />
          </section>
        </aside>

        <section className="chat-panel card">
          <div className="chat-header">
            <div>
              <h2>{activeSession ? activeSession.name : "Guest Chat"}</h2>
              <p>{activeSession ? "Session history loaded." : "Chat without saving."}</p>
            </div>
            <p className="hint">{error || "Enter a question and ask the assistant."}</p>
          </div>

          <div className="message-list">
            {messages.map((message, index) => (
              <article key={index} className={`message ${message.role}`}>
                <div className="message-label">{message.role === "assistant" ? "AI" : "You"}</div>
                <div className="message-body">
                  <ReactMarkdown remarkPlugins={[remarkGfm]}>{message.content}</ReactMarkdown>
                </div>
              </article>
            ))}
          </div>

          <div className="composer">
            <textarea
              placeholder="Ask anything..."
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
            />
            <button onClick={askAI} disabled={!question.trim() || loading}>
              {loading ? "Thinking..." : "Ask AI"}
            </button>
          </div>
        </section>
      </main>
    </div>
  );
}

export default App;
