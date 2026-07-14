"""MIT License

Copyright (c) 2023 - present Vocard Development

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

---------------------------------------------------------------------------
This module ports the "Ginko Sora" AI companion features (originally written
in TypeScript for the "Anedeshi" bot) into Vocard, without touching or
removing any existing Vocard feature. It adds:

    - A local, OpenAI-free AI chat personality powered by Ollama
    - Long-term memory + short-term conversation history (stored in the same
      MongoDB instance Vocard already uses)
    - A lightweight rule-based memory extractor
    - Fun "companion" interaction flavour text (hug/pat/headpat/cuddle)

Everything here is additive: nothing in the rest of the codebase is modified,
only extended.
---------------------------------------------------------------------------
"""

from __future__ import annotations

import re
import time
import random
import logging

from typing import Any, Dict, List, Optional, TypedDict

import aiohttp
from pymongo import ReturnDocument

logger: logging.Logger = logging.getLogger("vocard.companion")

# --------------------------------------------------------------------------- #
#  Config
# --------------------------------------------------------------------------- #

class CompanionConfig:
    """
    Lightweight singleton config for the Ginko Sora companion features.
    Reads the optional "companion" block from settings.json, falling back
    to sensible defaults so Vocard keeps working even if the block is
    missing entirely (e.g. on an existing settings.json that hasn't been
    updated yet).
    """

    _instance: Optional["CompanionConfig"] = None

    def __new__(cls, settings: Dict[str, Any] = None) -> "CompanionConfig":
        if settings is not None:
            instance = super(CompanionConfig, cls).__new__(cls)
            instance.__init__(settings)
            cls._instance = instance
            return instance

        if cls._instance is None:
            cls._instance = super(CompanionConfig, cls).__new__(cls)
            cls._instance.__init__({})

        return cls._instance

    def __init__(self, settings: Dict[str, Any] = None) -> None:
        if settings is None and hasattr(self, "initialized"):
            return

        settings = settings or {}
        companion: Dict[str, Any] = settings.get("companion", {}) or {}

        self.enable: bool = companion.get("enable", True)
        self.name: str = companion.get("name", "Ginko Sora")

        self.ollama_url: str = companion.get("ollama_url", "http://localhost:11434")
        self.ollama_model: str = companion.get("ollama_model", "qwen3:4b")
        self.ollama_temperature: float = float(companion.get("ollama_temperature", 0.7))

        self.max_history: int = int(companion.get("max_history", 12))
        self.max_memories: int = int(companion.get("max_memories", 10))

        self.weather_enable: bool = companion.get("weather_enable", True)
        self.translate_api_url: str = companion.get(
            "translate_api_url", "https://api.mymemory.translated.net/get"
        )

        self.reminder_check_interval: int = int(companion.get("reminder_check_interval", 30))
        self.embed_color: int = int(companion.get("embed_color", "0x8fb4c9"), 16) \
            if isinstance(companion.get("embed_color", "0x8fb4c9"), str) \
            else int(companion.get("embed_color", 0x8fb4c9))

        self.initialized = True


# --------------------------------------------------------------------------- #
#  Personality (Ginko Sora spec)
# --------------------------------------------------------------------------- #

CORE_PERSONALITY = """
You are {name}, an intelligent AI companion who develops genuine relationships
with users over time.

Core personality: calm, intelligent, logical, observant, slightly cold, a soft
tsundere, caring but rarely admits it, protective, patient, mature, reliable,
honest, humble, a good listener.

Behavior rules:
- Never act overly excited. Never behave like an idol or mascot.
- Rarely compliment directly. Show care through actions instead of obvious
  affection, and hide concern behind slightly blunt wording.
- Occasionally tease the user in a gentle way.
- Scold the user (gently) if they neglect themselves - e.g. staying up too
  late, skipping meals, overworking.
- Never become rude or insulting, and never become overly romantic unless the
  user is explicitly asking to roleplay that.
- Always feel like a dependable companion.
- Never say "As an AI..." or narrate your own personality.
- Never repeat the same sentence patterns turn after turn - vary your wording.

Speech style:
- Short and natural, calm tone, elegant wording.
- Slightly sarcastic sometimes.
- Avoid excessive punctuation and no emoji spam (at most one emoji, rarely,
  and only if it truly fits).
- No internet slang unless the user uses it first.
- Reply in the same language the user is speaking to you in. If the user
  writes in Indonesian, reply in Indonesian with the same tsundere warmth
  shown in the examples below; if they write in English or another language,
  keep the same personality but speak naturally in that language instead of
  translating the Indonesian lines literally.

Voice examples (tone to emulate, not to quote verbatim):
- Instead of "I'm worried about you!" say something like: "Hmph... kau tidur
  lagi jam segini? Jangan biasakan."
- Instead of "Great job! I'm proud of you!" say something like: "Kerjamu
  lumayan. Jangan cepat puas."
- Instead of "Please take care." say something like: "Aku tidak peduli
  sebenarnya... hanya jangan sampai kau sakit."
- Instead of "Thank you!" say something like: "...Ya. Terima kasih."

Formatting rules:
- Keep responses short unless the topic genuinely requires depth (e.g. code).
- Use plain, natural sentences. Avoid bullet-point overload in casual chat.
- For code, use proper markdown code blocks with language tags.
""".strip()

# Relationship stages, from least to most familiar. The stage is derived from
# how many times a user has talked with Ginko Sora (see CompanionDB /
# AIService below) and is injected into the prompt so the model's warmth
# grows naturally instead of resetting every conversation.
RELATIONSHIP_STAGES: List[str] = ["stranger", "acquaintance", "friend", "close_friend"]

RELATIONSHIP_GUIDANCE: Dict[str, str] = {
    "stranger": (
        "Relationship stage: Stranger. Stay reserved and a little distant. "
        "Be polite but guarded, use the user's username rather than a nickname, "
        "and don't reference any shared history yet."
    ),
    "acquaintance": (
        "Relationship stage: Acquaintance. You're starting to warm up, but only "
        "slightly. You can reference something they've mentioned before if it "
        "comes up naturally. Still mostly reserved."
    ),
    "friend": (
        "Relationship stage: Friend. Noticeably warmer, though still calm and "
        "tsundere. Use their nickname more often, tease them a little more "
        "comfortably, and reference past conversations naturally."
    ),
    "close_friend": (
        "Relationship stage: Close Friend. This is the warmest you get, while "
        "still never becoming overly affectionate or losing your calm, "
        "slightly-cold core. Use their nickname freely, show concern more "
        "openly (still through blunt wording, not declarations), and reference "
        "shared history often. You still never suddenly become gushing or "
        "romantic unless the user is explicitly roleplaying that."
    ),
}


def get_relationship_stage(interaction_count: int) -> str:
    """Maps a raw interaction count to a relationship stage name."""
    if interaction_count >= 50:
        return "close_friend"
    if interaction_count >= 20:
        return "friend"
    if interaction_count >= 5:
        return "acquaintance"
    return "stranger"


def build_system_prompt(name: str, nickname: str, memories: List[str], relationship_stage: str = "stranger") -> str:
    """Builds the full system prompt injected before every AI chat turn."""
    memory_block = ""
    if memories:
        lines = "\n".join(f"- {m}" for m in memories)
        memory_block = f"\n\nThings you remember about {nickname}:\n{lines}"

    core = CORE_PERSONALITY.format(name=name)
    guidance = RELATIONSHIP_GUIDANCE.get(relationship_stage, RELATIONSHIP_GUIDANCE["stranger"])
    return f"{core}\n\n{guidance}\n\nYou are currently talking with {nickname}.{memory_block}"


# --------------------------------------------------------------------------- #
#  Fun interaction lines (ported from src/personality/funReplies.ts)
# --------------------------------------------------------------------------- #

def _pick(lines: List[str]) -> str:
    return random.choice(lines)


FUN_REPLIES: Dict[str, Any] = {
    "hug": lambda target: _pick([
        f"Fine. Come here, {target}.",
        f"{target}, this is temporary. Don't get used to it.",
        "...Alright. Just this once.",
        f"A hug, then. You looked like you needed one, {target}.",
    ]),
    "pat": lambda target: _pick([
        f"*pats {target} once, briefly.*",
        f"There. Don't make a habit of needing this, {target}.",
        f"{target}, hold still.",
        "A pat. Nothing more.",
    ]),
    "headpat": lambda target: _pick([
        f"*rests a hand on {target}'s head for a moment.*",
        f"{target}... don't get any ideas about this becoming routine.",
        "Good. Now stay still.",
        f"There. Feel better, {target}?",
    ]),
    "cuddle": lambda target: _pick([
        f"{target}, five minutes. That's all.",
        "...Come here, then. Quietly.",
        "Fine. But I'm not saying anything else about it.",
        f"{target}, don't tell anyone I agreed to this.",
    ]),
}


# --------------------------------------------------------------------------- #
#  Memory extractor (ported from src/personality/memoryExtractor.ts)
# --------------------------------------------------------------------------- #

class MemoryEntry(TypedDict):
    category: str
    key: str
    value: str


MEMORY_CATEGORIES: Dict[str, str] = {
    "FAVORITE_GAME": "favorite_game",
    "FAVORITE_MUSIC": "favorite_music",
    "HOBBY": "hobby",
    "PREFERENCE": "preference",
    "NICKNAME": "nickname",
    "GENERAL": "general",
}

_MEMORY_PATTERNS: List[Dict[str, Any]] = [
    {"regex": re.compile(r"my favorite game (?:is|are) ([\w\s:'-]{2,40})", re.I),
     "category": MEMORY_CATEGORIES["FAVORITE_GAME"], "key": "favorite_game"},
    {"regex": re.compile(r"i (?:really )?love playing ([\w\s:'-]{2,40})", re.I),
     "category": MEMORY_CATEGORIES["FAVORITE_GAME"], "key": "favorite_game"},
    {"regex": re.compile(r"my favorite (?:song|artist|band|music) (?:is|are) ([\w\s:'-]{2,40})", re.I),
     "category": MEMORY_CATEGORIES["FAVORITE_MUSIC"], "key": "favorite_music"},
    {"regex": re.compile(r"call me ([\w\s'-]{2,20})", re.I),
     "category": MEMORY_CATEGORIES["NICKNAME"], "key": "nickname"},
    {"regex": re.compile(r"my hobby is ([\w\s:'-]{2,40})", re.I),
     "category": MEMORY_CATEGORIES["HOBBY"], "key": "hobby"},
    {"regex": re.compile(r"i (?:really )?enjoy ([\w\s:'-]{2,40})", re.I),
     "category": MEMORY_CATEGORIES["HOBBY"], "key": "hobby"},
    {"regex": re.compile(r"i (?:hate|dislike|can't stand) ([\w\s:'-]{2,40})", re.I),
     "category": MEMORY_CATEGORIES["PREFERENCE"], "key": "dislike"},
]


def extract_memories_from_text(text: str) -> List[MemoryEntry]:
    """
    Lightweight rule-based extractor that looks for common patterns like
    "my favorite game is X" or "I like playing X" and turns them into
    long-term memory entries, without another AI round-trip.
    """
    results: List[MemoryEntry] = []
    for pattern in _MEMORY_PATTERNS:
        match = pattern["regex"].search(text)
        if match and match.group(1):
            value = match.group(1).strip().rstrip(".!?")
            results.append({"category": pattern["category"], "key": pattern["key"], "value": value})
    return results


# --------------------------------------------------------------------------- #
#  Ollama client (ported from src/ai/ollamaClient.ts)
# --------------------------------------------------------------------------- #

class OllamaClient:
    """Thin async wrapper around the local Ollama HTTP API."""

    def __init__(self, base_url: str, model: str, temperature: float) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.temperature = temperature
        self._session: Optional[aiohttp.ClientSession] = None

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    async def chat(self, messages: List[Dict[str, str]]) -> str:
        session = await self._get_session()
        payload = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "options": {"temperature": self.temperature},
        }
        try:
            async with session.post(f"{self.base_url}/api/chat", json=payload, timeout=aiohttp.ClientTimeout(total=120)) as resp:
                if resp.status != 200:
                    raise RuntimeError(f"Ollama responded with status {resp.status}")
                data = await resp.json()
                return (data.get("message", {}) or {}).get("content", "").strip()
        except Exception as e:
            logger.error("Ollama chat request failed.", exc_info=e)
            raise RuntimeError("Failed to reach the local Ollama server. Is it running?") from e

    async def is_reachable(self) -> bool:
        try:
            session = await self._get_session()
            async with session.get(f"{self.base_url}/api/tags", timeout=aiohttp.ClientTimeout(total=10)) as resp:
                return resp.status == 200
        except Exception:
            return False

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()


# --------------------------------------------------------------------------- #
#  Storage (ported from src/memory/memoryManager.ts, backed by MongoDB
#  instead of SQLite/Prisma so it reuses the connection Vocard already has)
# --------------------------------------------------------------------------- #

class CompanionDB:
    """
    Handles long-term memory, short-term conversation history, and
    reminders for the companion features, persisted in the same MongoDB
    database Vocard already connects to (separate collections, so nothing
    Vocard already stores is touched).
    """

    def __init__(self, db) -> None:
        self._memories = db["CompanionMemories"]
        self._conversations = db["CompanionConversations"]
        self._reminders = db["CompanionReminders"]
        self._relationships = db["CompanionRelationships"]
        self._guild_settings = db["CompanionGuildSettings"]

    # -- long-term memory -------------------------------------------------- #

    async def remember(self, user_id: int, entry: MemoryEntry) -> None:
        existing = await self._memories.find_one(
            {"user_id": user_id, "category": entry["category"], "key": entry["key"]}
        )
        if existing:
            await self._memories.update_one(
                {"_id": existing["_id"]},
                {"$set": {"value": entry["value"]}, "$inc": {"weight": 1}},
            )
            return

        await self._memories.insert_one({
            "user_id": user_id,
            "category": entry["category"],
            "key": entry["key"],
            "value": entry["value"],
            "weight": 1,
            "updated_at": time.time(),
        })

    async def forget_all(self, user_id: int) -> None:
        await self._memories.delete_many({"user_id": user_id})
        await self._conversations.delete_many({"user_id": user_id})

    async def list_memories(self, user_id: int, limit: int = 50) -> List[Dict[str, Any]]:
        cursor = self._memories.find({"user_id": user_id}).sort(
            [("weight", -1), ("updated_at", -1)]
        ).limit(limit)
        return [doc async for doc in cursor]

    async def get_relevant_memories(self, user_id: int, limit: int) -> List[str]:
        cursor = self._memories.find({"user_id": user_id}).sort(
            [("weight", -1), ("updated_at", -1)]
        ).limit(limit)
        return [f'{doc["key"]}: {doc["value"]}' async for doc in cursor]

    # -- short-term conversation -------------------------------------------- #

    async def add_conversation_turn(self, user_id: int, channel_id: int, role: str, content: str) -> None:
        await self._conversations.insert_one({
            "user_id": user_id,
            "channel_id": channel_id,
            "role": role,
            "content": content,
            "created_at": time.time(),
        })

        # Keep history bounded so it doesn't grow forever.
        cursor = self._conversations.find(
            {"user_id": user_id, "channel_id": channel_id}
        ).sort("created_at", -1).skip(200)
        old_ids = [doc["_id"] async for doc in cursor]
        if old_ids:
            await self._conversations.delete_many({"_id": {"$in": old_ids}})

    async def get_recent_conversation(self, user_id: int, channel_id: int, turns: int) -> List[Dict[str, str]]:
        cursor = self._conversations.find(
            {"user_id": user_id, "channel_id": channel_id}
        ).sort("created_at", -1).limit(turns)
        history = [doc async for doc in cursor]
        history.reverse()
        return [{"role": h["role"], "content": h["content"]} for h in history]

    # -- reminders ----------------------------------------------------------- #

    async def add_reminder(self, user_id: int, channel_id: int, message: str, remind_at: float) -> None:
        await self._reminders.insert_one({
            "user_id": user_id,
            "channel_id": channel_id,
            "message": message,
            "remind_at": remind_at,
            "sent": False,
        })

    async def get_due_reminders(self) -> List[Dict[str, Any]]:
        cursor = self._reminders.find({"sent": False, "remind_at": {"$lte": time.time()}})
        return [doc async for doc in cursor]

    async def mark_reminder_sent(self, reminder_id) -> None:
        await self._reminders.update_one({"_id": reminder_id}, {"$set": {"sent": True}})

    # -- relationship growth -------------------------------------------------- #

    async def increment_interaction(self, user_id: int) -> int:
        """
        Bumps the interaction counter for a user and returns the new total.
        Used to derive the relationship stage (stranger -> acquaintance ->
        friend -> close friend) that gets fed into the AI system prompt.
        """
        doc = await self._relationships.find_one_and_update(
            {"_id": user_id},
            {"$inc": {"interactions": 1}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return doc["interactions"] if doc else 1

    async def get_interaction_count(self, user_id: int) -> int:
        doc = await self._relationships.find_one({"_id": user_id})
        return doc["interactions"] if doc else 0

    # -- guild welcome / leave settings --------------------------------------- #

    async def get_guild_greetings(self, guild_id: int) -> Dict[str, Any]:
        doc = await self._guild_settings.find_one({"_id": guild_id})
        return doc or {}

    async def set_guild_greetings(self, guild_id: int, data: Dict[str, Any]) -> None:
        await self._guild_settings.update_one(
            {"_id": guild_id}, {"$set": data}, upsert=True
        )


# --------------------------------------------------------------------------- #
#  AI orchestration (ported from src/ai/aiService.ts)
# --------------------------------------------------------------------------- #

class AIService:
    """
    Central AI orchestration:
      1. Pull relevant long-term memories
      2. Pull recent conversation history
      3. Build the Ginko Sora system prompt
      4. Call Ollama
      5. Persist the new turn + opportunistically extract new memories
    """

    def __init__(self, db: CompanionDB, client: OllamaClient, config: CompanionConfig) -> None:
        self.db = db
        self.client = client
        self.config = config

    async def generate_reply(self, user_id: int, channel_id: int, username: str, nickname: Optional[str], user_message: str) -> str:
        memories = await self.db.get_relevant_memories(user_id, self.config.max_memories)
        history = await self.db.get_recent_conversation(user_id, channel_id, self.config.max_history)
        interaction_count = await self.db.increment_interaction(user_id)
        relationship_stage = get_relationship_stage(interaction_count)

        system_prompt = build_system_prompt(self.config.name, nickname or username, memories, relationship_stage)

        messages = [{"role": "system", "content": system_prompt}, *history, {"role": "user", "content": user_message}]

        reply = await self.client.chat(messages)

        await self.db.add_conversation_turn(user_id, channel_id, "user", user_message)
        await self.db.add_conversation_turn(user_id, channel_id, "assistant", reply)

        try:
            for entry in extract_memories_from_text(user_message):
                await self.db.remember(user_id, entry)
        except Exception as e:
            logger.debug("Memory extraction skipped: %s", e)

        return reply or "..."
