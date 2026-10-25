import { useEffect, useRef, useState } from "react";
import "./App.css";
import logoImg from "./assets/logo.webp";
import {
  House,
  Plus,
  SignOut,
  ChatText,
  Trash,
  Sparkle,
  BookBookmark,
  FilePdf,
  Paperclip,
  PaperPlaneTilt,
  X,
  SidebarSimple,
  GraduationCap,
  ClockCounterClockwise,
  Stop,
  Play,
  Copy,
  ShareNetwork,
  PencilSimple,
  Check,
  Sun,
  Moon,
  MagnifyingGlass,
  PushPin,
  CaretLineLeft,
  CaretLineRight,
} from "@phosphor-icons/react";



import Login from "./pages/Login";

import Signup from "./pages/Signup";

import ResetPassword from "./pages/ResetPassword";

import LandingPage from "./pages/LandingPage";



const API_BASE = "http://127.0.0.1:8000/api";



const CHAT_API = `${API_BASE}/chat`;

const AUTH_API = `${API_BASE}/auth`;

const PDF_UPLOAD_API = `${API_BASE}/upload-pdf`;

const PDF_CHAT_API = `${API_BASE}/pdf-chat`;



function formatMessageTime(dateOrStr) {
  if (!dateOrStr) {
    return new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }
  try {
    const d = new Date(dateOrStr);
    if (isNaN(d.getTime())) return String(dateOrStr);
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  } catch {
    return String(dateOrStr || "");
  }
}

const WELCOME_MESSAGE = {
  role: "assistant",
  content:
    "Hello! I’m the LDRP-ITR AI Assistant.\n Ask me anything about LDRP, Syllabus, Courses, and Academic Information.",
  timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
};



const suggestedQuestions = [

  "What is the credit of Software Testing?",

  "What subjects are in MCA Semester 3?",

  "What is the MCA-37 subject?",

  "What is the total credit of Semester 3?",

];



function getStoredToken() {

  return (

    localStorage.getItem("access_token") ||

    sessionStorage.getItem("access_token")

  );

}



function getSavedUser() {

  try {

    const localUser = localStorage.getItem("user");



    if (localUser) {

      return JSON.parse(localUser);

    }



    const sessionUser = sessionStorage.getItem("user");



    if (sessionUser) {

      return JSON.parse(sessionUser);

    }



    return null;

  } catch {

    return null;

  }

}



function clearAuth() {

  localStorage.removeItem("access_token");

  localStorage.removeItem("user");



  sessionStorage.removeItem("access_token");

  sessionStorage.removeItem("user");

}



function ChatApp({ user, onLogout }) {
  const [theme, setTheme] = useState(() => {
    try {
      return localStorage.getItem("ldrp_theme") || "dark";
    } catch {
      return "dark";
    }
  });

  const toggleTheme = () => {
    setTheme((prev) => (prev === "dark" ? "light" : "dark"));
  };

  useEffect(() => {
    try {
      localStorage.setItem("ldrp_theme", theme);
    } catch {}
    document.documentElement.setAttribute("data-theme", theme);
    if (theme === "light") {
      document.documentElement.classList.add("theme-light");
      document.documentElement.classList.remove("theme-dark");
    } else {
      document.documentElement.classList.add("theme-dark");
      document.documentElement.classList.remove("theme-light");
    }
  }, [theme]);

  const [messages, setMessages] = useState([WELCOME_MESSAGE]);

  const [question, setQuestion] = useState("");

  const [started, setStarted] = useState(false);

  const [loading, setLoading] = useState(false);
  const [wasStopped, setWasStopped] = useState(false);

  // PDF states

  const [uploadedPdf, setUploadedPdf] = useState(null);

  const [uploadingPdf, setUploadingPdf] = useState(false);



  const fileInputRef = useRef(null);
  const messagesEndRef = useRef(null);
  const abortControllerRef = useRef(null);
  const lastStoppedRequestRef = useRef(null);

  const [pdfAttachmentSent, setPdfAttachmentSent] = useState(false);

  const [expandedSources, setExpandedSources] = useState({});

  const [conversationId, setConversationId] = useState(null);



  const [history, setHistory] = useState([]);

  const [historyLoading, setHistoryLoading] = useState(true);

  const [historyOpen, setHistoryOpen] = useState(true);
  const [showHistorySearch, setShowHistorySearch] = useState(false);
  const [historySearch, setHistorySearch] = useState("");
  const [historyFilter, setHistoryFilter] = useState("all"); // "all" | "pinned"

  const [pinnedIds, setPinnedIds] = useState(() => {
    try {
      const saved = localStorage.getItem("ldrp_pinned_chats");
      return saved ? JSON.parse(saved) : [];
    } catch {
      return [];
    }
  });

  const [renamingId, setRenamingId] = useState(null);
  const [renameTitle, setRenameTitle] = useState("");

  const togglePinConversation = (e, id) => {
    e.stopPropagation();
    setPinnedIds((prev) => {
      const next = prev.includes(id) ? prev.filter((pId) => pId !== id) : [...prev, id];
      try {
        localStorage.setItem("ldrp_pinned_chats", JSON.stringify(next));
      } catch {}
      return next;
    });
  };

  const startRenaming = (e, id, currentTitle) => {
    e.stopPropagation();
    setRenamingId(id);
    setRenameTitle(currentTitle || "");
  };

  const cancelRename = (e) => {
    if (e) e.stopPropagation();
    setRenamingId(null);
    setRenameTitle("");
  };

  const saveRename = async (id) => {
    const trimmed = renameTitle.trim();
    if (!trimmed) {
      setRenamingId(null);
      return;
    }
    setHistory((prev) =>
      prev.map((item) => (item.id === id ? { ...item, title: trimmed } : item))
    );
    setRenamingId(null);
    setRenameTitle("");

    try {
      await fetch(`${CHAT_API}/${id}`, {
        method: "PATCH",
        headers: {
          "Content-Type": "application/json",
          ...authHeaders(),
        },
        body: JSON.stringify({ title: trimmed }),
      });
    } catch {
      // Keep optimistic title update
    }
  };

  const baseHistory = history.filter((item) => {
    if (historyFilter === "pinned" && !pinnedIds.includes(item.id)) return false;
    if (!historySearch.trim()) return true;
    return item.title?.toLowerCase().includes(historySearch.toLowerCase());
  });

  const pinnedHistory = baseHistory.filter((item) => pinnedIds.includes(item.id));
  const unpinnedHistory = baseHistory.filter((item) => !pinnedIds.includes(item.id));

  const [confirmDialog, setConfirmDialog] = useState(null);

  useEffect(() => {
    if (!confirmDialog) return;
    const handleModalKey = (e) => {
      if (e.key === "Escape") {
        setConfirmDialog(null);
      }
    };
    window.addEventListener("keydown", handleModalKey);
    return () => window.removeEventListener("keydown", handleModalKey);
  }, [confirmDialog]);

  const promptDeleteChat = (e, item) => {
    e.stopPropagation();
    setConfirmDialog({
      type: "delete_chat",
      id: item.id,
      title: "Delete chat?",
      message: `Are you sure you want to delete "${item.title || "this conversation"}"? This action cannot be undone.`,
      confirmLabel: "Delete",
      danger: true,
    });
  };

  const promptLogout = (e) => {
    if (e) e.stopPropagation();
    setConfirmDialog({
      type: "logout",
      title: "Log out of LDRP AI?",
      message: `Are you sure you want to log out of your session (${user?.name || user?.email || "Academic Workspace"})?`,
      confirmLabel: "Log out",
      danger: true,
    });
  };

  const [deletingId, setDeletingId] = useState(null);

  // Message action states (Copy, Share, Edit)
  const [copiedId, setCopiedId] = useState(null);
  const [editingIndex, setEditingIndex] = useState(null);
  const [editText, setEditText] = useState("");

  const handleCopy = (content, id) => {
    if (!content) return;
    navigator.clipboard.writeText(content);
    setCopiedId(id);
    setTimeout(() => {
      setCopiedId(null);
    }, 2000);
  };

  const handleShare = async (content, id) => {
    if (!content) return;
    if (navigator.share) {
      try {
        await navigator.share({
          title: "LDRP AI Assistant",
          text: content,
        });
        return;
      } catch (e) {
        if (e.name !== "AbortError") {
          handleCopy(content, id);
        }
        return;
      }
    }
    handleCopy(content, id);
  };

  const startEditing = (idx, currentText) => {
    setEditingIndex(idx);
    setEditText(currentText);
  };

  const cancelEditing = () => {
    setEditingIndex(null);
    setEditText("");
  };

  const handleSaveEdit = (idx) => {
    const trimmed = editText.trim();
    if (!trimmed) return;
    setEditingIndex(null);
    setEditText("");
    setMessages((prev) => prev.slice(0, idx));
    sendMessage(trimmed);
  };



  const authHeaders = () => {

    const token = getStoredToken();



    return token

      ? {

          Authorization: `Bearer ${token}`,

        }

      : {};

  };



  // ---------------------------------------------------------

  // LOAD CHAT HISTORY

  // ---------------------------------------------------------



  const loadHistory = async () => {

    setHistoryLoading(true);



    try {

      const response = await fetch(`${CHAT_API}/history`, {

        headers: {

          ...authHeaders(),

        },

      });



      if (!response.ok) {

        if (response.status === 401) {

          onLogout();

        }



        setHistory([]);

        return;

      }



      const data = await response.json();



      setHistory(Array.isArray(data) ? data : []);

    } catch {

      setHistory([]);

    } finally {

      setHistoryLoading(false);

    }

  };



  useEffect(() => {
    window.scrollTo(0, 0);
    loadHistory();
  }, []);

  useEffect(() => {
    if (started && messagesEndRef.current) {
      messagesEndRef.current.scrollIntoView({ behavior: "smooth" });
    }
  }, [messages, loading, started]);



  // ---------------------------------------------------------

  // LOAD CONVERSATION

  // ---------------------------------------------------------



  const loadConversation = async (id) => {

    if (loading || id === conversationId) return;



    try {

      const response = await fetch(`${CHAT_API}/${id}`, {

        headers: {

          ...authHeaders(),

        },

      });



      if (!response.ok) {

        if (response.status === 401) {

          onLogout();

        }



        return;

      }



      const data = await response.json();



      const loadedMessages =
        data.messages && data.messages.length > 0
          ? data.messages.map((message) => ({
              role: message.role,
              content: message.content,
              sources: message.sources || [],
              created_at: message.created_at,
              timestamp: formatMessageTime(message.created_at),
            }))
          : [WELCOME_MESSAGE];



      setConversationId(data.id);

      setMessages(loadedMessages);

      setStarted(loadedMessages.length > 1);

      setExpandedSources({});

      setQuestion("");



      // Uploaded PDF belongs to the current temporary session.

      setUploadedPdf(null);
      setPdfAttachmentSent(false);

    } catch {

      // Keep current chat if loading fails.

    }

  };



  // ---------------------------------------------------------

  // PDF UPLOAD

  // ---------------------------------------------------------



  const handlePdfUpload = async (event) => {
    const file = event.target.files?.[0];

    if (!file) return;

    if (
      file.type !== "application/pdf" &&
      !file.name.toLowerCase().endsWith(".pdf")
    ) {
      alert("Please select a PDF file.");
      return;
    }

    setUploadingPdf(true);
    setPdfAttachmentSent(false);

    // Show the selected filename immediately.
    setUploadedPdf({
      documentId: null,
      filename: file.name,
      pages: null,
      chunks: null,
    });

    const formData = new FormData();
    formData.append("file", file);

    try {
      const token = getStoredToken();

      if (!token) {
        throw new Error("Your login session has expired.");
      }

      const response = await fetch(PDF_UPLOAD_API, {
        method: "POST",
        headers: {
          Authorization: `Bearer ${token}`,
        },
        body: formData,
      });

      const data = await response.json();

      if (!response.ok) {
        throw new Error(
          data.detail || "PDF upload failed."
        );
      }

      setUploadedPdf({
        documentId: data.document_id,
        filename: data.filename || file.name,
        pages: data.pages,
        chunks: data.chunks,
      });

      setStarted(true);

      // The selected PDF stays in the composer until the user sends a question.
    } catch (error) {
      setUploadedPdf(null);

      setMessages((prev) => [
        ...prev,
        {
          role: "assistant",
          content:
            `❌ PDF upload failed.\n\n${
              error.message || "Unknown error"
            }`,
          error: true,
        },
      ]);
    } finally {
      setUploadingPdf(false);

      if (fileInputRef.current) {
        fileInputRef.current.value = "";
      }
    }
  };

  // ---------------------------------------------------------

  // REMOVE PDF

  // ---------------------------------------------------------



  const removeUploadedPdf = () => {
    setUploadedPdf(null);
    setPdfAttachmentSent(false);
  };



  // ---------------------------------------------------------
  // STOP GENERATING
  // ---------------------------------------------------------

  const stopGenerating = () => {
    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
      abortControllerRef.current = null;
    }
    const timeNow = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    setLoading(false);
    setWasStopped(true);
    setMessages((prev) => [
      ...prev,
      {
        role: "assistant",
        content: "Response generation stopped.",
        stopped: true,
        timestamp: timeNow,
      },
    ]);
  };

  // ---------------------------------------------------------
  // CONTINUE GENERATING (RESUME FROM EXISTING MESSAGE)
  // ---------------------------------------------------------

  const continueGenerating = async () => {
    const lastReq = lastStoppedRequestRef.current;
    if (!lastReq || loading || uploadingPdf) return;

    setWasStopped(false);

    // Remove the "Response generation stopped." bubble
    setMessages((prev) => {
      if (prev.length > 0 && prev[prev.length - 1].stopped) {
        return prev.slice(0, -1);
      }
      return prev;
    });

    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
    }
    const controller = new AbortController();
    abortControllerRef.current = controller;

    setLoading(true);

    try {
      const token = getStoredToken();

      if (!token) {
        throw new Error("Your login session has expired.");
      }

      let response;

      if (lastReq.isPdf) {
        if (!lastReq.pdfDocumentId) {
          throw new Error("Please wait until the PDF upload finishes.");
        }

        response = await fetch(PDF_CHAT_API, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Authorization: `Bearer ${token}`,
          },
          body: JSON.stringify({
            document_id: lastReq.pdfDocumentId,
            question: lastReq.question,
          }),
          signal: controller.signal,
        });
      } else {
        const body = {
          question: lastReq.question,
        };

        if (conversationId !== null) {
          body.conversation_id = conversationId;
        }

        response = await fetch(CHAT_API, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Authorization: `Bearer ${token}`,
          },
          body: JSON.stringify(body),
          signal: controller.signal,
        });
      }

      const data = await response.json();

      if (!response.ok) {
        if (response.status === 401) {
          onLogout();
          return;
        }

        throw new Error(data.detail || "Unable to generate an answer.");
      }

      if (data.conversation_id) {
        setConversationId(data.conversation_id);
      }

      const timeNow = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
      setMessages((prev) => [
        ...prev,
        {
          role: "assistant",
          content:
            data.answer ||
            "I could not generate an answer.",
          sources: data.sources || [],
          needsWebSearch: data.needs_web_search,
          timestamp: timeNow,
        },
      ]);

      if (!lastReq.isPdf) {
        await loadHistory();
      }
    } catch (error) {
      if (error.name === "AbortError") {
        return;
      }

      setMessages((prev) => [
        ...prev,
        {
          role: "assistant",
          content:
            error.message ||
            "I couldn't connect to the LDRP AI server.",
          error: true,
        },
      ]);
    } finally {
      if (abortControllerRef.current === controller) {
        abortControllerRef.current = null;
      }
      setLoading(false);
    }
  };

  // ---------------------------------------------------------
  // SEND MESSAGE
  // ---------------------------------------------------------

  const sendMessage = async (text = question) => {
    const userQuestion = text.trim();

    if (!userQuestion || loading || uploadingPdf) return;

    setWasStopped(false);

    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
    }
    const controller = new AbortController();
    abortControllerRef.current = controller;

    // Move the selected PDF into the first user message, like ChatGPT.
    const attachmentForMessage =
      uploadedPdf && !pdfAttachmentSent
        ? { ...uploadedPdf }
        : null;

    lastStoppedRequestRef.current = {
      question: userQuestion,
      attachment: attachmentForMessage,
      isPdf: !!uploadedPdf,
      pdfDocumentId: uploadedPdf?.documentId,
    };

    setStarted(true);

    if (attachmentForMessage) {
      setPdfAttachmentSent(true);
    }

    const userTimeNow = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    setMessages((prev) => [
      ...prev,
      {
        role: "user",
        content: userQuestion,
        attachment: attachmentForMessage,
        timestamp: userTimeNow,
      },
    ]);

    setQuestion("");
    setLoading(true);

    try {
      const token = getStoredToken();

      if (!token) {
        throw new Error("Your login session has expired.");
      }

      let response;

      // -----------------------------------------------------
      // IF PDF IS UPLOADED
      // -----------------------------------------------------

      if (uploadedPdf) {
        if (!uploadedPdf.documentId) {
          throw new Error(
            "Please wait until the PDF upload finishes."
          );
        }

        response = await fetch(PDF_CHAT_API, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Authorization: `Bearer ${token}`,
          },
          body: JSON.stringify({
            document_id: uploadedPdf.documentId,
            question: userQuestion,
          }),
          signal: controller.signal,
        });
      }

      // -----------------------------------------------------
      // NORMAL LDRP RAG CHAT
      // -----------------------------------------------------

      else {
        const body = {
          question: userQuestion,
        };

        if (conversationId !== null) {
          body.conversation_id = conversationId;
        }

        response = await fetch(CHAT_API, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Authorization: `Bearer ${token}`,
          },
          body: JSON.stringify(body),
          signal: controller.signal,
        });
      }

      const data = await response.json();

      if (!response.ok) {
        if (response.status === 401) {
          onLogout();
          return;
        }

        throw new Error(
          data.detail || "Unable to generate an answer."
        );
      }

      // Normal chat creates/updates conversation.
      if (data.conversation_id) {
        setConversationId(data.conversation_id);
      }

      const aiTimeNow = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
      setMessages((prev) => [
        ...prev,
        {
          role: "assistant",
          content:
            data.answer ||
            "I could not generate an answer.",
          sources: data.sources || [],
          needsWebSearch: data.needs_web_search,
          timestamp: aiTimeNow,
        },
      ]);

      // Refresh history only for normal LDRP conversations.
      if (!uploadedPdf) {
        await loadHistory();
      }
    } catch (error) {
      if (error.name === "AbortError") {
        return;
      }

      setMessages((prev) => [
        ...prev,
        {
          role: "assistant",
          content:
            error.message ||
            "I couldn't connect to the LDRP AI server.",
          error: true,
        },
      ]);
    } finally {
      if (abortControllerRef.current === controller) {
        abortControllerRef.current = null;
      }
      setLoading(false);
    }
  };

  // ---------------------------------------------------------
  // ENTER KEY
  // ---------------------------------------------------------

  const handleKeyDown = (event) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      if (!loading) {
        sendMessage();
      }
    }
  };

  // ---------------------------------------------------------
  // NEW CHAT
  // ---------------------------------------------------------

  const newChat = () => {
    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
      abortControllerRef.current = null;
    }
    lastStoppedRequestRef.current = null;
    setLoading(false);
    setWasStopped(false);
    setConversationId(null);
    setMessages([WELCOME_MESSAGE]);
    setQuestion("");
    setStarted(false);
    setExpandedSources({});

    // Clear temporary uploaded PDF.
    setUploadedPdf(null);
    setPdfAttachmentSent(false);

    if (fileInputRef.current) {
      fileInputRef.current.value = "";
    }
  };



  // ---------------------------------------------------------
  // DELETE CONVERSATION EXECUTION
  // ---------------------------------------------------------

  const executeDelete = async (id) => {
    setDeletingId(id);

    try {
      const response = await fetch(`${CHAT_API}/${id}`, {
        method: "DELETE",
        headers: {
          ...authHeaders(),
        },
      });

      if (!response.ok) {
        if (response.status === 401) {
          onLogout();
        }
        return;
      }

      setHistory((prev) => prev.filter((item) => item.id !== id));
      setPinnedIds((prev) => {
        const next = prev.filter((pId) => pId !== id);
        try {
          localStorage.setItem("ldrp_pinned_chats", JSON.stringify(next));
        } catch {}
        return next;
      });

      if (conversationId === id) {
        newChat();
      }
    } finally {
      setDeletingId(null);
    }
  };

// ---------------------------------------------------------
  // UI & RENDER (AskFlow Reference Redesign with Dark Blue Palette)
  // ---------------------------------------------------------

  const getGreeting = () => {
    const hour = new Date().getHours();
    if (hour < 12) return "Good Morning";
    if (hour < 18) return "Good Afternoon";
    return "Good Evening";
  };

  const userName = user?.name ? user.name.trim().split(" ")[0] : "Student";

  const promptCards = [
    {
      icon: <BookBookmark size={24} weight="duotone" />,
      prompt: "What is the credit of Software Testing?",
      desc: "Check MCA syllabus credit weightage and subject requirements.",
    },
    {
      icon: <GraduationCap size={24} weight="duotone" />,
      prompt: "What subjects are in MCA Semester 3?",
      desc: "View the list of subjects, electives, and curriculum structure.",
    },
    {
      icon: <Sparkle size={24} weight="duotone" />,
      prompt: "What is the MCA-37 subject?",
      desc: "Detailed course overview, prerequisites, and learning objectives.",
    },
  ];

  const quickPills = [
    { label: "MCA Syllabus", prompt: "What subjects are in MCA Semester 3?" },
    { label: "Course Credits", prompt: "What is the total credit of Semester 3?" },
    { label: "Software Testing", prompt: "What is the credit of Software Testing?" },
    { label: "MCA-37 Subject", prompt: "What is the MCA-37 subject?" },
    { label: "Upload Syllabus PDF", action: "upload" },
  ];

  return (
    <div
      className={`askflow-layout ${theme === "light" ? "theme-light" : "theme-dark"}`}
      data-theme={theme}
    >
      {/* Ambient background glows (Honey Ember multi-orb architecture) */}
      <div className="askflow-bg" aria-hidden="true">
        <div className="askflow-bg-base" />
        <div className="askflow-glow glow-1" />
        <div className="askflow-glow glow-2" />
        <div className="askflow-glow glow-3" />
        <div className="askflow-glow glow-4" />
        <div className="askflow-grid" />
      </div>

      {/* Hidden PDF file picker */}
      <input
        ref={fileInputRef}
        type="file"
        accept=".pdf,application/pdf"
        onChange={handlePdfUpload}
        style={{ display: "none" }}
      />

      {/* LEFT SIDEBAR */}
      <aside className={`askflow-sidebar ${historyOpen ? "open" : "collapsed"}`}>
        {/* Clickable Edge Strip to toggle Expand/Collapse */}
        <div
          className="askflow-sidebar-edge-bar"
          onClick={() => setHistoryOpen((v) => !v)}
          title={historyOpen ? "Click edge to collapse" : "Click edge to expand"}
          role="button"
          tabIndex={0}
        />

        {/* Sidebar Header */}
        <div
          className="askflow-sidebar-header"
          onClick={(e) => {
            if (e.target.closest("button") || e.target.closest(".askflow-brand")) return;
            setHistoryOpen((v) => !v);
          }}
          title={!historyOpen ? "Click to expand sidebar" : undefined}
        >
          {historyOpen ? (
            <>
              <div
                className="askflow-brand"
                onClick={newChat}
                role="button"
                tabIndex={0}
                title="Start new chat"
              >
                <img src={logoImg} alt="LDRP Logo" className="askflow-brand-img" />
                <div className="askflow-brand-info">
                  <span className="askflow-brand-title">LDRP AI</span>
                  <span className="askflow-brand-sub">AI Academic Assistant</span>
                </div>
              </div>
              <div className="askflow-sidebar-header-actions">
                <button
                  type="button"
                  className={`askflow-sidebar-action-btn ${showHistorySearch ? "active" : ""}`}
                  onClick={() => setShowHistorySearch((v) => !v)}
                  title="Search chats"
                  aria-label="Search chats"
                >
                  <MagnifyingGlass size={17} weight="bold" />
                </button>
                <button
                  type="button"
                  className="askflow-sidebar-toggle"
                  onClick={() => setHistoryOpen(false)}
                  title="Collapse sidebar"
                  aria-label="Collapse sidebar"
                >
                  <CaretLineLeft size={19} weight="bold" />
                </button>
              </div>
            </>
          ) : (
            <div
              className="askflow-rail-header"
              onClick={() => setHistoryOpen(true)}
              role="button"
              tabIndex={0}
              title="Click to expand sidebar"
            >
              <button
                type="button"
                className="askflow-rail-toggle-btn"
                onClick={(e) => {
                  e.stopPropagation();
                  setHistoryOpen(true);
                }}
                title="Expand sidebar"
                aria-label="Expand sidebar"
              >
                <img src={logoImg} alt="LDRP AI" className="askflow-rail-brand-img" />
                <span className="askflow-rail-hover-icon">
                  <CaretLineRight size={17} weight="bold" />
                </span>
              </button>
            </div>
          )}
        </div>

        {/* Collapsed Rail Body */}
        {!historyOpen ? (
          <div className="askflow-rail-body">
            <button
              type="button"
              className="askflow-rail-item-btn highlight"
              onClick={newChat}
              title="New chat"
              aria-label="New chat"
            >
              <PencilSimple size={18} weight="bold" />
            </button>
            <button
              type="button"
              className="askflow-rail-item-btn"
              onClick={() => {
                setHistoryOpen(true);
                setShowHistorySearch(true);
              }}
              title="Search conversations"
              aria-label="Search conversations"
            >
              <MagnifyingGlass size={18} weight="bold" />
            </button>
            <button
              type="button"
              className={`askflow-rail-item-btn ${historyFilter === "pinned" ? "active" : ""}`}
              onClick={() => {
                setHistoryFilter("pinned");
                setHistoryOpen(true);
              }}
              title="Pinned conversations (show only pinned)"
              aria-label="Pinned conversations"
            >
              <PushPin size={18} weight={pinnedIds.length > 0 ? "fill" : "bold"} />
            </button>
            <button
              type="button"
              className={`askflow-rail-item-btn ${historyFilter === "all" ? "active" : ""}`}
              onClick={() => {
                setHistoryFilter("all");
                setHistoryOpen(true);
              }}
              title="All conversations"
              aria-label="All conversations"
            >
              <ChatText size={18} weight="bold" />
            </button>
          </div>
        ) : (
          /* Expanded Sidebar Content */
          <>
            <div className="askflow-sidebar-nav">
              <button
                type="button"
                className="askflow-new-chat-btn"
                onClick={newChat}
                title="Start a new chat"
              >
                <PencilSimple size={17} weight="bold" />
                <span>New chat</span>
              </button>
            </div>

            {/* In-sidebar Search Bar */}
            {showHistorySearch && (
              <div className="askflow-history-search-wrap">
                <MagnifyingGlass size={14} weight="bold" className="askflow-search-icon" />
                <input
                  type="text"
                  placeholder="Search chats..."
                  value={historySearch}
                  onChange={(e) => setHistorySearch(e.target.value)}
                  className="askflow-history-search-input"
                  autoFocus
                />
                {historySearch && (
                  <button
                    type="button"
                    onClick={() => setHistorySearch("")}
                    className="askflow-search-clear"
                    title="Clear search"
                  >
                    <X size={12} weight="bold" />
                  </button>
                )}
              </div>
            )}

            {/* History Section */}
            <div className="askflow-history-section">
              {historyFilter === "pinned" && (
                <div className="askflow-filter-banner">
                  <span>Filtered: Pinned ({pinnedHistory.length})</span>
                  <button
                    type="button"
                    className="askflow-filter-banner-btn"
                    onClick={() => setHistoryFilter("all")}
                  >
                    Show all
                  </button>
                </div>
              )}

              <div className="askflow-history-list">
                {historyLoading ? (
                  <div className="askflow-history-status">
                    <div className="askflow-spinner" />
                    <span>Loading chats...</span>
                  </div>
                ) : baseHistory.length === 0 ? (
                  <div className="askflow-history-empty">
                    <Sparkle size={18} weight="fill" />
                    <span>
                      {historyFilter === "pinned"
                        ? "No pinned conversations yet"
                        : historySearch
                        ? "No matching chats"
                        : "No conversations yet"}
                    </span>
                    {historyFilter === "pinned" && (
                      <button
                        type="button"
                        className="askflow-view-all-link"
                        onClick={() => setHistoryFilter("all")}
                      >
                        Show all conversations
                      </button>
                    )}
                  </div>
                ) : (
                  <>
                    {/* PINNED SECTION (Always displayed first if any pinned) */}
                    {pinnedHistory.length > 0 && (
                      <div className="askflow-history-group">
                        <div className="askflow-history-group-title">
                          <PushPin size={12} weight="fill" />
                          <span>PINNED ({pinnedHistory.length})</span>
                        </div>
                        {pinnedHistory.map((item) => (
                          <div
                            key={item.id}
                            className={`askflow-history-item ${
                              conversationId === item.id ? "active" : ""
                            } is-pinned`}
                            onClick={() => loadConversation(item.id)}
                            role="button"
                            tabIndex={0}
                          >
                            <ChatText size={15} weight="fill" className="askflow-item-icon" />

                            {renamingId === item.id ? (
                              <div
                                className="askflow-item-rename-wrap"
                                onClick={(e) => e.stopPropagation()}
                              >
                                <input
                                  type="text"
                                  value={renameTitle}
                                  onChange={(e) => setRenameTitle(e.target.value)}
                                  onKeyDown={(e) => {
                                    if (e.key === "Enter") saveRename(item.id);
                                    if (e.key === "Escape") cancelRename(e);
                                  }}
                                  className="askflow-item-rename-input"
                                  autoFocus
                                />
                                <button
                                  type="button"
                                  className="askflow-rename-action-btn check"
                                  onClick={() => saveRename(item.id)}
                                  title="Save"
                                >
                                  <Check size={12} weight="bold" />
                                </button>
                                <button
                                  type="button"
                                  className="askflow-rename-action-btn cancel"
                                  onClick={cancelRename}
                                  title="Cancel"
                                >
                                  <X size={12} weight="bold" />
                                </button>
                              </div>
                            ) : (
                              <>
                                <div className="askflow-item-text">
                                  <strong title={item.title}>{item.title}</strong>
                                </div>
                                <div className="askflow-item-actions">
                                  <button
                                    type="button"
                                    className="askflow-item-btn pin active"
                                    onClick={(e) => togglePinConversation(e, item.id)}
                                    title="Unpin chat"
                                    aria-label="Unpin chat"
                                  >
                                    <PushPin size={13} weight="fill" />
                                  </button>
                                  <button
                                    type="button"
                                    className="askflow-item-btn rename"
                                    onClick={(e) => startRenaming(e, item.id, item.title)}
                                    title="Rename chat"
                                    aria-label="Rename chat"
                                  >
                                    <PencilSimple size={13} />
                                  </button>
                                  <button
                                    type="button"
                                    className="askflow-item-btn delete"
                                    onClick={(e) => promptDeleteChat(e, item)}
                                    title="Delete conversation"
                                    aria-label="Delete conversation"
                                  >
                                    {deletingId === item.id ? "…" : <Trash size={13} weight="bold" />}
                                  </button>
                                </div>
                              </>
                            )}
                          </div>
                        ))}
                      </div>
                    )}

                    {/* RECENT / UNPINNED SECTION */}
                    {historyFilter !== "pinned" && unpinnedHistory.length > 0 && (
                      <div className="askflow-history-group">
                        <div className="askflow-history-group-title">
                          <span>{pinnedHistory.length > 0 ? "RECENT" : "CHATS"}</span>
                        </div>
                        {unpinnedHistory.map((item) => (
                          <div
                            key={item.id}
                            className={`askflow-history-item ${
                              conversationId === item.id ? "active" : ""
                            }`}
                            onClick={() => loadConversation(item.id)}
                            role="button"
                            tabIndex={0}
                          >
                            <ChatText size={15} weight="bold" className="askflow-item-icon" />

                            {renamingId === item.id ? (
                              <div
                                className="askflow-item-rename-wrap"
                                onClick={(e) => e.stopPropagation()}
                              >
                                <input
                                  type="text"
                                  value={renameTitle}
                                  onChange={(e) => setRenameTitle(e.target.value)}
                                  onKeyDown={(e) => {
                                    if (e.key === "Enter") saveRename(item.id);
                                    if (e.key === "Escape") cancelRename(e);
                                  }}
                                  className="askflow-item-rename-input"
                                  autoFocus
                                />
                                <button
                                  type="button"
                                  className="askflow-rename-action-btn check"
                                  onClick={() => saveRename(item.id)}
                                  title="Save"
                                >
                                  <Check size={12} weight="bold" />
                                </button>
                                <button
                                  type="button"
                                  className="askflow-rename-action-btn cancel"
                                  onClick={cancelRename}
                                  title="Cancel"
                                >
                                  <X size={12} weight="bold" />
                                </button>
                              </div>
                            ) : (
                              <>
                                <div className="askflow-item-text">
                                  <strong title={item.title}>{item.title}</strong>
                                </div>
                                <div className="askflow-item-actions">
                                  <button
                                    type="button"
                                    className="askflow-item-btn pin"
                                    onClick={(e) => togglePinConversation(e, item.id)}
                                    title="Pin chat"
                                    aria-label="Pin chat"
                                  >
                                    <PushPin size={13} weight="bold" />
                                  </button>
                                  <button
                                    type="button"
                                    className="askflow-item-btn rename"
                                    onClick={(e) => startRenaming(e, item.id, item.title)}
                                    title="Rename chat"
                                    aria-label="Rename chat"
                                  >
                                    <PencilSimple size={13} />
                                  </button>
                                  <button
                                    type="button"
                                    className="askflow-item-btn delete"
                                    onClick={(e) => promptDeleteChat(e, item)}
                                    title="Delete conversation"
                                    aria-label="Delete conversation"
                                  >
                                    {deletingId === item.id ? "…" : <Trash size={13} weight="bold" />}
                                  </button>
                                </div>
                              </>
                            )}
                          </div>
                        ))}
                      </div>
                    )}
                  </>
                )}
              </div>
            </div>
          </>
        )}

        {/* Sidebar Footer */}
        <div className="askflow-sidebar-footer">
          {historyOpen ? (
            <div className="askflow-user-card">
              <div className="askflow-user-avatar">
                {(user?.name || "U").slice(0, 2).toUpperCase()}
              </div>
              <div className="askflow-user-meta">
                <strong>{user?.name || "Student"}</strong>
                <span>{user?.email || "Academic Workspace"}</span>
              </div>
              <button
                type="button"
                className="askflow-logout-btn"
                onClick={promptLogout}
                title="Logout"
                aria-label="Logout"
              >
                <SignOut size={17} weight="bold" />
              </button>
            </div>
          ) : (
            <div className="askflow-rail-footer-content">
              <div
                className="askflow-rail-user-avatar"
                onClick={() => setHistoryOpen(true)}
                title={`${user?.name || "Student"} • Click to expand`}
                role="button"
                tabIndex={0}
              >
                {(user?.name || "U").slice(0, 2).toUpperCase()}
              </div>
              <button
                type="button"
                className="askflow-rail-logout-btn"
                onClick={promptLogout}
                title="Log out"
                aria-label="Log out"
              >
                <SignOut size={16} weight="bold" />
              </button>
            </div>
          )}
        </div>
      </aside>

      {/* MAIN CHAT WORKSPACE */}
      <div className="askflow-workspace">
        <div className="askflow-top-bar">
          <div />
          <button
            type="button"
            className="askflow-top-theme-toggle"
            onClick={toggleTheme}
            title={`Switch to ${theme === "dark" ? "Light" : "Dark"} mode`}
            aria-label="Toggle theme"
          >
            {theme === "dark" ? <Moon size={16} weight="bold" /> : <Sun size={16} weight="bold" />}
          </button>
        </div>

        {/* CHAT CONTENT CANVAS */}
        <div className="askflow-content-area">
          {!started ? (
            /* WELCOME HERO & 3 SUGGESTION CARDS */
            <section className="askflow-hero-stage">
              <div className="askflow-waving-hand" aria-hidden="true">
                👋
              </div>
              <h1 className="askflow-hero-title">
                {getGreeting()}, {userName}
              </h1>
              <p className="askflow-hero-subtitle">
                What are you thinking about?
              </p>

              <div className="askflow-cards-row">
                {promptCards.map((card, idx) => (
                  <button
                    key={idx}
                    type="button"
                    className="askflow-card"
                    onClick={() => sendMessage(card.prompt)}
                  >
                    <div className="askflow-card-icon-wrap">{card.icon}</div>
                    <div className="askflow-card-body">
                      <p className="askflow-card-prompt">{card.prompt}</p>
                      <span className="askflow-card-desc">{card.desc}</span>
                    </div>
                  </button>
                ))}
              </div>
            </section>
          ) : (
            /* ACTIVE CONVERSATION THREAD */
            <section className="askflow-messages-thread">
              {messages.map((message, index) => (
                <div
                  key={`${conversationId || "new"}-${index}`}
                  className={`askflow-msg-row ${message.role}`}
                >
                  {message.role === "assistant" && (
                    <img src={logoImg} alt="LDRP AI" className="askflow-ai-logo" />
                  )}

                  <div className="askflow-msg-content">
                    {message.role === "assistant" && (
                      <div className="askflow-msg-header">
                        <span className="askflow-msg-label">LDRP AI</span>
                      </div>
                    )}

                    {message.role === "user" && message.attachment && (
                      <div
                        className="askflow-msg-attachment"
                        title={message.attachment.filename}
                      >
                        <div className="askflow-msg-pdf-icon">PDF</div>
                        <div className="askflow-msg-pdf-info">
                          <strong>{message.attachment.filename}</strong>
                          <small>{message.attachment.pages ?? "—"} pages</small>
                        </div>
                      </div>
                    )}

                    {message.role === "user" && editingIndex === index ? (
                      <div className="askflow-edit-wrap">
                        <textarea
                          value={editText}
                          onChange={(e) => setEditText(e.target.value)}
                          className="askflow-edit-textarea"
                          rows={Math.max(2, Math.min(editText.split("\n").length, 6))}
                          autoFocus
                        />
                        <div className="askflow-edit-actions">
                          <button
                            type="button"
                            className="askflow-edit-cancel"
                            onClick={cancelEditing}
                          >
                            Cancel
                          </button>
                          <button
                            type="button"
                            className="askflow-edit-submit"
                            onClick={() => handleSaveEdit(index)}
                            disabled={!editText.trim()}
                          >
                            Save & Resend
                          </button>
                        </div>
                      </div>
                    ) : (
                      <div
                        className={`askflow-bubble ${
                          message.error ? "error" : ""
                        } ${message.stopped ? "stopped" : ""}`}
                      >
                        <div className="askflow-text">{message.content}</div>
                      </div>
                    )}

                    {/* Action buttons below message */}
                    {message.role === "user" && editingIndex !== index && (
                      <div className="askflow-msg-actions user">
                        {(message.timestamp || message.created_at) && (
                          <span className="askflow-msg-time">
                            {formatMessageTime(message.timestamp || message.created_at)}
                          </span>
                        )}
                        <button
                          type="button"
                          className={`askflow-action-btn ${
                            copiedId === `user-${index}` ? "copied" : ""
                          }`}
                          onClick={() => handleCopy(message.content, `user-${index}`)}
                          title={copiedId === `user-${index}` ? "Copied!" : "Copy"}
                          aria-label="Copy message"
                        >
                          {copiedId === `user-${index}` ? (
                            <Check size={14} weight="bold" />
                          ) : (
                            <Copy size={14} />
                          )}
                        </button>
                        <button
                          type="button"
                          className="askflow-action-btn"
                          onClick={() => handleShare(message.content, `user-${index}`)}
                          title="Share"
                          aria-label="Share message"
                        >
                          <ShareNetwork size={14} />
                        </button>
                        <button
                          type="button"
                          className="askflow-action-btn"
                          onClick={() => startEditing(index, message.content)}
                          title="Edit"
                          aria-label="Edit message"
                        >
                          <PencilSimple size={14} />
                        </button>
                      </div>
                    )}

                    {/* Sources */}
                    {message.sources && message.sources.length > 0 && (() => {
                      const isExpanded = !!expandedSources[index];
                      const visibleSources = isExpanded
                        ? message.sources
                        : message.sources.slice(0, 1);
                      const hiddenCount = Math.max(
                        message.sources.length - 1,
                        0
                      );

                      return (
                        <div className="askflow-sources">
                          <div className="askflow-sources-head">
                            <BookBookmark size={14} weight="bold" />
                            <span>Sources</span>
                          </div>

                          {visibleSources.map((source, sIdx) => (
                            <div
                              key={`${index}-${sIdx}`}
                              className="askflow-source-card"
                            >
                              <div className="askflow-source-icon">
                                {source.source_type === "pdf" ? (
                                  <FilePdf size={15} weight="bold" />
                                ) : (
                                  <BookBookmark size={15} weight="bold" />
                                )}
                              </div>
                              <div className="askflow-source-info">
                                <strong>
                                  {source.title || source.source || "LDRP Source"}
                                </strong>
                                <span>
                                  {source.source_type === "pdf"
                                    ? `PDF • Page ${source.page ?? "N/A"}`
                                    : "Official LDRP Portal"}
                                </span>
                              </div>
                              {source.url && (
                                <a
                                  href={source.url}
                                  target="_blank"
                                  rel="noopener noreferrer"
                                  className="askflow-source-link"
                                >
                                  Open ↗
                                </a>
                              )}
                            </div>
                          ))}

                          {message.sources.length > 1 && (
                            <button
                              type="button"
                              className="askflow-sources-toggle"
                              onClick={() =>
                                setExpandedSources((prev) => ({
                                  ...prev,
                                  [index]: !isExpanded,
                                }))
                              }
                            >
                              {isExpanded
                                ? "− Show less"
                                : `+ View ${hiddenCount} more`}
                            </button>
                          )}
                        </div>
                      );
                    })()}

                    {/* Action buttons below assistant message */}
                    {message.role === "assistant" && (
                      <div className="askflow-msg-actions assistant">
                        <button
                          type="button"
                          className={`askflow-action-btn ${
                            copiedId === `assistant-${index}` ? "copied" : ""
                          }`}
                          onClick={() => handleCopy(message.content, `assistant-${index}`)}
                          title={copiedId === `assistant-${index}` ? "Copied!" : "Copy"}
                          aria-label="Copy response"
                        >
                          {copiedId === `assistant-${index}` ? (
                            <Check size={14} weight="bold" />
                          ) : (
                            <Copy size={14} />
                          )}
                        </button>
                        <button
                          type="button"
                          className="askflow-action-btn"
                          onClick={() => handleShare(message.content, `assistant-${index}`)}
                          title="Share"
                          aria-label="Share response"
                        >
                          <ShareNetwork size={14} />
                        </button>
                        {(message.timestamp || message.created_at) && (
                          <span className="askflow-msg-time">
                            {formatMessageTime(message.timestamp || message.created_at)}
                          </span>
                        )}
                      </div>
                    )}
                  </div>
                </div>
              ))}

              {/* Thinking / Loading Bubble */}
              {loading && (
                <div className="askflow-msg-row assistant">
                  <img src={logoImg} alt="LDRP AI" className="askflow-ai-logo" />
                  <div className="askflow-msg-content">
                    <div className="askflow-msg-header">
                      <span className="askflow-msg-label">LDRP AI</span>
                      <span className="askflow-msg-time">Generating...</span>
                    </div>
                    <div className="askflow-bubble loading-bubble">
                      <div className="askflow-dots">
                        <span />
                        <span />
                        <span />
                        <small>
                          {uploadedPdf
                            ? "Reading uploaded PDF..."
                            : "Searching knowledge base..."}
                        </small>
                      </div>
                    </div>
                  </div>
                </div>
              )}
              <div ref={messagesEndRef} />
            </section>
          )}
        </div>

        {/* FLOATING COMPOSER */}
        <div className="askflow-composer-area">
          {/* Quick Prompt Pills above the input */}
          <div className="askflow-quick-pills">
            {quickPills.map((pill, pIdx) => (
              <button
                key={pIdx}
                type="button"
                className="askflow-pill"
                onClick={() => {
                  if (pill.action === "upload") {
                    fileInputRef.current?.click();
                  } else {
                    sendMessage(pill.prompt);
                  }
                }}
              >
                {pill.label}
              </button>
            ))}
          </div>

          <div className="askflow-composer-box">
            {/* Attached PDF Preview */}
            {uploadedPdf && !pdfAttachmentSent && (
              <div className="askflow-composer-pdf-chip" title={uploadedPdf.filename}>
                <div className="askflow-pdf-chip-icon">PDF</div>
                <div className="askflow-pdf-chip-info">
                  <strong>{uploadedPdf.filename}</strong>
                  <small>
                    {uploadingPdf
                      ? "Uploading and reading PDF…"
                      : `${uploadedPdf.pages ?? "—"} pages · ${
                          uploadedPdf.chunks ?? "—"
                        } text chunks`}
                  </small>
                </div>
                {uploadingPdf ? (
                  <span className="askflow-chip-spinner" />
                ) : (
                  <button
                    type="button"
                    className="askflow-chip-remove"
                    onClick={removeUploadedPdf}
                    disabled={uploadingPdf || loading}
                    title="Remove PDF"
                    aria-label="Remove uploaded PDF"
                  >
                    <X size={14} weight="bold" />
                  </button>
                )}
              </div>
            )}

            {/* Main Input Row */}
            <div className="askflow-composer-row">
              <button
                type="button"
                className="askflow-attach-btn"
                onClick={() => fileInputRef.current?.click()}
                disabled={loading || uploadingPdf}
                title="Upload syllabus PDF"
                aria-label="Upload PDF"
              >
                {uploadingPdf ? "…" : <Paperclip size={19} weight="bold" />}
              </button>

              <textarea
                value={question}
                onChange={(e) => {
                  setQuestion(e.target.value);
                  if (wasStopped && e.target.value) {
                    setWasStopped(false);
                  }
                }}
                onKeyDown={handleKeyDown}
                placeholder="Ask LDRP AI anything..."
                rows={1}
                disabled={loading}
              />

              {loading ? (
                <button
                  type="button"
                  className="askflow-send-btn stop-btn"
                  onClick={stopGenerating}
                  title="Stop generating"
                  aria-label="Stop generating"
                >
                  <Stop size={15} weight="fill" />
                </button>
              ) : wasStopped && !question.trim() ? (
                <button
                  type="button"
                  className="askflow-send-btn continue-btn"
                  onClick={continueGenerating}
                  disabled={uploadingPdf}
                  title="Continue response"
                  aria-label="Continue response"
                >
                  <Play size={16} weight="fill" style={{ marginLeft: "2px" }} />
                </button>
              ) : (
                <button
                  type="button"
                  className="askflow-send-btn"
                  onClick={() => sendMessage()}
                  disabled={!question.trim() || uploadingPdf}
                  title="Send message"
                  aria-label="Send message"
                >
                  <PaperPlaneTilt size={18} weight="fill" />
                </button>
              )}
            </div>
          </div>

          <div className="askflow-footer-caption">
            {uploadedPdf
              ? "PDF Chat • Answers are based on your uploaded document"
              : "LDRP-AI can make mistakes, please double check."}
          </div>
        </div>
      </div>

      {/* CONFIRMATION DIALOG MODAL */}
      {confirmDialog && (
        <div
          className="askflow-modal-backdrop"
          onClick={() => setConfirmDialog(null)}
          role="dialog"
          aria-modal="true"
        >
          <div
            className="askflow-modal-card"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="askflow-modal-header">
              <div
                className={`askflow-modal-icon-badge ${
                  confirmDialog.danger ? "danger" : "primary"
                }`}
              >
                {confirmDialog.type === "logout" ? (
                  <SignOut size={22} weight="bold" />
                ) : (
                  <Trash size={22} weight="bold" />
                )}
              </div>
              <button
                type="button"
                className="askflow-modal-close"
                onClick={() => setConfirmDialog(null)}
                title="Close"
                aria-label="Close"
              >
                <X size={16} weight="bold" />
              </button>
            </div>

            <div className="askflow-modal-body">
              <h3 className="askflow-modal-title">{confirmDialog.title}</h3>
              <p className="askflow-modal-message">{confirmDialog.message}</p>
            </div>

            <div className="askflow-modal-actions">
              <button
                type="button"
                className="askflow-modal-btn cancel"
                onClick={() => setConfirmDialog(null)}
              >
                Cancel
              </button>
              <button
                type="button"
                className={`askflow-modal-btn confirm ${
                  confirmDialog.danger ? "danger" : "primary"
                }`}
                onClick={() => {
                  if (confirmDialog.type === "logout") {
                    setConfirmDialog(null);
                    onLogout();
                  } else if (confirmDialog.type === "delete_chat") {
                    const idToDelete = confirmDialog.id;
                    setConfirmDialog(null);
                    executeDelete(idToDelete);
                  }
                }}
              >
                {confirmDialog.confirmLabel || "Confirm"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}


// ---------------------------------------------------------

// MAIN APP

// ---------------------------------------------------------



function App() {

  const [screen, setScreen] =

    useState("landing");



  const [user, setUser] = useState(null);



  useEffect(() => {

    const checkAuthentication = async () => {



      // Password reset links

      const params = new URLSearchParams(

        window.location.search

      );



      const resetToken =

        params.get("reset_token");



      if (resetToken) {

        setScreen("reset");

        return;

      }



      const token = getStoredToken();



      if (!token) {

        return;

      }



      try {

   
const controller = new AbortController();
const timeoutId = setTimeout(() => controller.abort(), 10000);

let response;

try {
  response = await fetch(`${AUTH_API}/me`, {
    headers: {
      Authorization: `Bearer ${token}`,
    },
    signal: controller.signal,
  });
} finally {
  clearTimeout(timeoutId);
}




        if (!response.ok) {

          clearAuth();

          setUser(null);

          return;

        }



        const data = await response.json();



        const currentUser = {

          id: data.id,

          name: data.name,

          email: data.email,

        };



        const remembered =

          localStorage.getItem(

            "access_token"

          );



        const storage = remembered

          ? localStorage

          : sessionStorage;



        storage.setItem(

          "user",

          JSON.stringify(currentUser)

        );



        setUser(currentUser);

      } catch {

        clearAuth();

        setUser(null);

      }

    };



    checkAuthentication();

  }, []);



  const handleLogin = (loginData) => {
    try {
      localStorage.setItem("has_account", "true");
    } catch {}
    setUser(loginData);
    setScreen("chat");
  };

  const handleSignup = (signupData) => {
    try {
      localStorage.setItem("has_account", "true");
    } catch {}
    setUser(signupData);
    setScreen("chat");
  };



  const handleLogout = () => {

    clearAuth();

    setUser(null);

    setScreen("landing");

  };



  // Landing

  if (screen === "landing") {

    return (

      <LandingPage

        user={user}

        onNavigateLogin={() => setScreen("login")}

        onNavigateSignup={() => setScreen("signup")}

        onNavigateChat={() => setScreen("chat")}

      />

    );

  }



  // Reset password

  if (screen === "reset") {



    const params = new URLSearchParams(

      window.location.search

    );



    const resetToken =

      params.get("reset_token");



    return (

      <ResetPassword

        resetToken={resetToken}

        onBackToLogin={() => {

          window.history.replaceState(

            {},

            document.title,

            window.location.pathname

          );



          setScreen("login");

        }}

      />

    );

  }



  // Login

  if (screen === "login") {

    return (

      <Login

        onLogin={handleLogin}

        onShowSignup={() =>

          setScreen("signup")

        }

        onNavigateLanding={() =>

          setScreen("landing")

        }

      />

    );

  }



  // Signup

  if (screen === "signup") {

    return (

      <Signup

        onSignup={handleSignup}

        onShowLogin={() =>

          setScreen("login")

        }

        onNavigateLanding={() =>

          setScreen("landing")

        }

      />

    );

  }



  // Chat

  return (

    <ChatApp

      user={user || getSavedUser()}

      onLogout={handleLogout}

    />

  );

}



export default App;