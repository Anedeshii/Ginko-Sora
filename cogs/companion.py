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
Ginko Sora companion cog.

Ported from the "Anedeshi" (Ginko Sora) TypeScript bot into Vocard's Python /
discord.py cog system. This is purely additive: it doesn't touch any other
cog, and none of Vocard's existing music/playlist/settings commands are
changed or removed. It sits alongside them as a new set of commands:

    /chat            - talk with Ginko Sora (local Ollama AI)
    /memory          - see what Ginko Sora remembers about you
    /resetmemory     - erase what Ginko Sora remembers about you
    /hug /pat /headpat /cuddle - fun companion interactions
    /reminder        - set a reminder
    /weather         - check current weather (Open-Meteo, no API key needed)
    /translate       - translate text
    /userinfo        - show info about a member
    /serverinfo      - show info about the current server
    /avatar          - show a member's avatar
---------------------------------------------------------------------------
"""

import time

import discord
import aiohttp
import voicelink
import function as func

from discord import app_commands
from discord.ext import commands, tasks
from function import cooldown_check, get_aliases, logger

from voicelink import MongoDBHandler
from voicelink.companion import (
    CompanionConfig,
    CompanionDB,
    OllamaClient,
    AIService,
    FUN_REPLIES,
)

DEFAULT_WELCOME_MESSAGE = "Hmph... {user} baru saja tiba di {server}. Jangan bikin onar, ya."
DEFAULT_LEAVE_MESSAGE = "{user} pergi dari {server}... yah. Bukan berarti aku peduli."


class Companion(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.config = CompanionConfig(func.open_json("settings.json"))

        self.db: CompanionDB | None = None
        self.ai: AIService | None = None
        self.client: OllamaClient | None = None

        if self.config.enable:
            self.client = OllamaClient(
                self.config.ollama_url, self.config.ollama_model, self.config.ollama_temperature
            )
            self.reminder_loop.change_interval(seconds=self.config.reminder_check_interval)
            self.reminder_loop.start()

    def cog_unload(self) -> None:
        self.reminder_loop.cancel()
        if self.client:
            self.bot.loop.create_task(self.client.close())

    async def _ensure_db(self) -> CompanionDB:
        """Lazily binds to the Mongo database Vocard already connected to."""
        if self.db is None:
            database = MongoDBHandler.get_database()
            if database is None:
                raise RuntimeError("Database is not ready yet. Please try again in a moment.")
            self.db = CompanionDB(database)
            self.ai = AIService(self.db, self.client, self.config)
        return self.db

    def _companion_embed(self, description: str, title: str = None) -> discord.Embed:
        embed = discord.Embed(description=description, color=self.config.embed_color)
        if title:
            embed.title = title
        embed.set_footer(text=self.config.name)
        return embed

    # ----------------------------------------------------------------- #
    #  AI chat + memory
    # ----------------------------------------------------------------- #

    @commands.hybrid_command(name="chat", aliases=get_aliases("chat"))
    @app_commands.describe(message="What do you want to say?")
    @commands.dynamic_cooldown(cooldown_check, commands.BucketType.user)
    async def chat(self, ctx: commands.Context, *, message: str) -> None:
        """Talk with Ginko Sora."""
        if not self.config.enable:
            return await ctx.send("The companion AI is currently disabled in settings.", ephemeral=True)

        await ctx.defer()
        try:
            await self._ensure_db()
            nickname = getattr(ctx.author, "nick", None) or ctx.author.display_name
            reply = await self.ai.generate_reply(
                user_id=ctx.author.id,
                channel_id=ctx.channel.id,
                username=ctx.author.name,
                nickname=nickname,
                user_message=message,
            )
            await ctx.send(embed=self._companion_embed(reply))
        except Exception as e:
            logger.error("Error in /chat command.", exc_info=e)
            await ctx.send("...Something interrupted my thinking. Try again in a moment.", ephemeral=True)

    @commands.hybrid_command(name="memory", aliases=get_aliases("memory"))
    @commands.dynamic_cooldown(cooldown_check, commands.BucketType.user)
    async def memory(self, ctx: commands.Context) -> None:
        """See what Ginko Sora remembers about you."""
        await ctx.defer(ephemeral=True)
        db = await self._ensure_db()
        memories = await db.list_memories(ctx.author.id)

        if not memories:
            return await ctx.send(
                "Nothing yet. We haven't talked long enough for me to remember anything specific.",
                ephemeral=True,
            )

        grouped: dict[str, list[str]] = {}
        for m in memories:
            grouped.setdefault(m["category"], []).append(m["value"])

        description = "\n\n".join(
            f"**{category.replace('_', ' ').title()}**\n" + "\n".join(f"- {v}" for v in values)
            for category, values in grouped.items()
        )

        embed = self._companion_embed(description, title="What I remember")
        embed.set_footer(text=f"{self.config.name} · use /resetmemory to clear this")
        await ctx.send(embed=embed, ephemeral=True)

    @commands.hybrid_command(name="resetmemory", aliases=get_aliases("resetmemory"))
    @commands.dynamic_cooldown(cooldown_check, commands.BucketType.user)
    async def resetmemory(self, ctx: commands.Context) -> None:
        """Erase everything Ginko Sora remembers about you."""
        await ctx.defer(ephemeral=True)
        db = await self._ensure_db()
        await db.forget_all(ctx.author.id)
        await ctx.send(
            "Done. It's gone - as if we never talked at all. A clean start, if you want one.",
            ephemeral=True,
        )

    # ----------------------------------------------------------------- #
    #  Fun companion interactions
    # ----------------------------------------------------------------- #

    async def _fun_command(self, ctx: commands.Context, kind: str, member: discord.Member = None) -> None:
        target = member.mention if member else ctx.author.mention
        text = FUN_REPLIES[kind](target)
        await ctx.send(embed=self._companion_embed(text))

    @commands.hybrid_command(name="hug", aliases=get_aliases("hug"))
    @app_commands.describe(member="Who do you want to hug?")
    async def hug(self, ctx: commands.Context, member: discord.Member = None) -> None:
        """Ask Ginko Sora for a hug."""
        await self._fun_command(ctx, "hug", member)

    @commands.hybrid_command(name="pat", aliases=get_aliases("pat"))
    @app_commands.describe(member="Who do you want to pat?")
    async def pat(self, ctx: commands.Context, member: discord.Member = None) -> None:
        """Ask Ginko Sora for a pat."""
        await self._fun_command(ctx, "pat", member)

    @commands.hybrid_command(name="headpat", aliases=get_aliases("headpat"))
    @app_commands.describe(member="Who do you want to headpat?")
    async def headpat(self, ctx: commands.Context, member: discord.Member = None) -> None:
        """Ask Ginko Sora for a headpat."""
        await self._fun_command(ctx, "headpat", member)

    @commands.hybrid_command(name="cuddle", aliases=get_aliases("cuddle"))
    @app_commands.describe(member="Who do you want to cuddle?")
    async def cuddle(self, ctx: commands.Context, member: discord.Member = None) -> None:
        """Ask Ginko Sora for a cuddle."""
        await self._fun_command(ctx, "cuddle", member)

    # ----------------------------------------------------------------- #
    #  Reminders
    # ----------------------------------------------------------------- #

    @commands.hybrid_command(name="reminder", aliases=get_aliases("reminder"))
    @app_commands.describe(minutes="Remind you in how many minutes?", message="What should I remind you about?")
    async def reminder(self, ctx: commands.Context, minutes: app_commands.Range[int, 1, 10080], *, message: str) -> None:
        """Set a reminder."""
        db = await self._ensure_db()
        remind_at = time.time() + minutes * 60
        await db.add_reminder(ctx.author.id, ctx.channel.id, message, remind_at)
        await ctx.send(f'Noted. I\'ll remind you in {minutes} minute(s): "{message}"')

    @tasks.loop(seconds=30)
    async def reminder_loop(self) -> None:
        await self.bot.wait_until_ready()
        if self.db is None:
            return
        try:
            due = await self.db.get_due_reminders()
            for r in due:
                channel = self.bot.get_channel(r["channel_id"])
                if channel:
                    try:
                        await channel.send(f'<@{r["user_id"]}> {self.config.name}: "{r["message"]}"')
                    except Exception:
                        pass
                await self.db.mark_reminder_sent(r["_id"])
        except Exception as e:
            logger.error("Error while checking reminders.", exc_info=e)

    # ----------------------------------------------------------------- #
    #  Utility: weather / translate / userinfo / serverinfo / avatar
    # ----------------------------------------------------------------- #

    @commands.hybrid_command(name="weather", aliases=get_aliases("weather"))
    @app_commands.describe(location="City name")
    async def weather(self, ctx: commands.Context, *, location: str) -> None:
        """Check the current weather for a location."""
        if not self.config.weather_enable:
            return await ctx.send("Weather lookups are disabled in settings.", ephemeral=True)

        await ctx.defer()
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    "https://geocoding-api.open-meteo.com/v1/search",
                    params={"name": location, "count": 1},
                ) as geo_res:
                    geo_data = await geo_res.json()

                place = (geo_data.get("results") or [None])[0]
                if not place:
                    return await ctx.send(f'Couldn\'t find a place called "{location}".')

                async with session.get(
                    "https://api.open-meteo.com/v1/forecast",
                    params={"latitude": place["latitude"], "longitude": place["longitude"], "current_weather": "true"},
                ) as weather_res:
                    weather_data = await weather_res.json()

            current = weather_data.get("current_weather", {})
            title = f'Weather in {place["name"]}' + (f', {place["country"]}' if place.get("country") else "")
            embed = self._companion_embed("", title=title)
            embed.add_field(name="Temperature", value=f'{current.get("temperature")}°C', inline=True)
            embed.add_field(name="Wind", value=f'{current.get("windspeed")} km/h', inline=True)
            embed.set_footer(text="Data: open-meteo.com")
            await ctx.send(embed=embed)
        except Exception as e:
            logger.error("Error in /weather command.", exc_info=e)
            await ctx.send("The weather service isn't responding right now.")

    @commands.hybrid_command(name="translate", aliases=get_aliases("translate"))
    @app_commands.describe(text="Text to translate", target="Target language code, e.g. en, ja, id")
    async def translate(self, ctx: commands.Context, target: str, *, text: str) -> None:
        """Translate text into another language."""
        await ctx.defer()
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    self.config.translate_api_url,
                    params={"q": text, "langpair": f"auto|{target}"},
                ) as res:
                    data = await res.json()

            translated = (data.get("responseData") or {}).get("translatedText")
            if not translated:
                return await ctx.send("Couldn't translate that.")

            embed = self._companion_embed("")
            embed.add_field(name="Original", value=text[:1024], inline=False)
            embed.add_field(name=f"Translated ({target})", value=translated[:1024], inline=False)
            await ctx.send(embed=embed)
        except Exception as e:
            logger.error("Error in /translate command.", exc_info=e)
            await ctx.send("Translation service is unavailable right now.")

    @commands.hybrid_command(name="userinfo", aliases=get_aliases("userinfo"))
    @app_commands.describe(member="Whose info do you want to see?")
    async def userinfo(self, ctx: commands.Context, member: discord.Member = None) -> None:
        """Show info about a member."""
        member = member or ctx.author
        embed = discord.Embed(color=self.config.embed_color)
        embed.set_author(name=str(member), icon_url=member.display_avatar.url)
        embed.set_thumbnail(url=member.display_avatar.url)
        embed.add_field(name="ID", value=member.id, inline=True)
        embed.add_field(name="Bot", value=str(member.bot), inline=True)
        embed.add_field(name="Nickname", value=member.nick or "None", inline=True)
        embed.add_field(name="Joined Server", value=discord.utils.format_dt(member.joined_at, "R") if member.joined_at else "Unknown", inline=True)
        embed.add_field(name="Account Created", value=discord.utils.format_dt(member.created_at, "R"), inline=True)
        roles = [r.mention for r in reversed(member.roles) if r.name != "@everyone"]
        embed.add_field(name=f"Roles [{len(roles)}]", value=" ".join(roles) if roles else "None", inline=False)
        await ctx.send(embed=embed)

    @commands.hybrid_command(name="serverinfo", aliases=get_aliases("serverinfo"))
    async def serverinfo(self, ctx: commands.Context) -> None:
        """Show info about the current server."""
        guild = ctx.guild
        embed = discord.Embed(title=guild.name, color=self.config.embed_color)
        if guild.icon:
            embed.set_thumbnail(url=guild.icon.url)
        embed.add_field(name="Owner", value=str(guild.owner) if guild.owner else "Unknown", inline=True)
        embed.add_field(name="Members", value=guild.member_count, inline=True)
        embed.add_field(name="Roles", value=len(guild.roles), inline=True)
        embed.add_field(name="Text Channels", value=len(guild.text_channels), inline=True)
        embed.add_field(name="Voice Channels", value=len(guild.voice_channels), inline=True)
        embed.add_field(name="Created", value=discord.utils.format_dt(guild.created_at, "R"), inline=True)
        await ctx.send(embed=embed)

    @commands.hybrid_command(name="avatar", aliases=get_aliases("avatar"))
    @app_commands.describe(member="Whose avatar do you want to see?")
    async def avatar(self, ctx: commands.Context, member: discord.Member = None) -> None:
        """Show a member's avatar."""
        member = member or ctx.author
        embed = discord.Embed(title=f"{member.display_name}'s avatar", color=self.config.embed_color)
        embed.set_image(url=member.display_avatar.url)
        await ctx.send(embed=embed)

    # ----------------------------------------------------------------- #
    #  Welcome / leave messages (admin)
    # ----------------------------------------------------------------- #

    @commands.hybrid_command(name="setwelcome", aliases=get_aliases("setwelcome"))
    @app_commands.describe(
        channel="Channel where welcome messages will be sent",
        message="Use {user} for mention and {server} for server name. Leave empty to use the default.",
    )
    @commands.has_permissions(manage_guild=True)
    @commands.dynamic_cooldown(cooldown_check, commands.BucketType.guild)
    async def setwelcome(self, ctx: commands.Context, channel: discord.TextChannel, *, message: str = None) -> None:
        """Set the welcome channel and message (admin only)."""
        db = await self._ensure_db()
        data = await db.get_guild_greetings(ctx.guild.id)
        data.update({
            "channel_id": channel.id,
            "welcome_message": message or data.get("welcome_message") or DEFAULT_WELCOME_MESSAGE,
            "welcome_enable": True,
        })
        await db.set_guild_greetings(ctx.guild.id, data)
        await ctx.send(f"Fine. Welcome messages will go to {channel.mention} from now on.")

    @commands.hybrid_command(name="setleave", aliases=get_aliases("setleave"))
    @app_commands.describe(
        message="Use {user} for username and {server} for server name. Leave empty to use the default.",
    )
    @commands.has_permissions(manage_guild=True)
    @commands.dynamic_cooldown(cooldown_check, commands.BucketType.guild)
    async def setleave(self, ctx: commands.Context, *, message: str = None) -> None:
        """Set the leave message, sent to the same channel as welcome messages (admin only)."""
        db = await self._ensure_db()
        data = await db.get_guild_greetings(ctx.guild.id)
        data.update({
            "leave_message": message or data.get("leave_message") or DEFAULT_LEAVE_MESSAGE,
            "leave_enable": True,
        })
        await db.set_guild_greetings(ctx.guild.id, data)
        await ctx.send("Noted. I'll say something when someone leaves.")

    @commands.hybrid_command(name="welcometoggle", aliases=get_aliases("welcometoggle"))
    @app_commands.describe(enabled="Turn welcome/leave messages on or off")
    @commands.has_permissions(manage_guild=True)
    @commands.dynamic_cooldown(cooldown_check, commands.BucketType.guild)
    async def welcometoggle(self, ctx: commands.Context, enabled: bool) -> None:
        """Turn welcome/leave messages on or off without losing your saved settings (admin only)."""
        db = await self._ensure_db()
        data = await db.get_guild_greetings(ctx.guild.id)
        data.update({"welcome_enable": enabled, "leave_enable": enabled})
        await db.set_guild_greetings(ctx.guild.id, data)
        await ctx.send(f"Welcome/leave messages are now {'on' if enabled else 'off'}.")

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        if member.bot or not self.config.enable:
            return
        try:
            db = await self._ensure_db()
        except Exception:
            return

        data = await db.get_guild_greetings(member.guild.id)
        if not data.get("welcome_enable") or not data.get("channel_id"):
            return

        channel = member.guild.get_channel(data["channel_id"])
        if not channel:
            return

        message = (data.get("welcome_message") or DEFAULT_WELCOME_MESSAGE) \
            .replace("{user}", member.mention).replace("{server}", member.guild.name)
        try:
            await channel.send(message)
        except Exception as e:
            logger.error("Error sending welcome message.", exc_info=e)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        if member.bot or not self.config.enable:
            return
        try:
            db = await self._ensure_db()
        except Exception:
            return

        data = await db.get_guild_greetings(member.guild.id)
        if not data.get("leave_enable") or not data.get("channel_id"):
            return

        channel = member.guild.get_channel(data["channel_id"])
        if not channel:
            return

        message = (data.get("leave_message") or DEFAULT_LEAVE_MESSAGE) \
            .replace("{user}", member.name).replace("{server}", member.guild.name)
        try:
            await channel.send(message)
        except Exception as e:
            logger.error("Error sending leave message.", exc_info=e)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Companion(bot))
