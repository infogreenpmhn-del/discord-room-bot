import json
import os
import threading
from tempfile import NamedTemporaryFile
from uuid import uuid4
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
import discord
from discord import app_commands, ui
from discord.ext import commands
from flask import Flask

# --- Render 포트 바인딩용 가짜 웹 서버 ---
app = Flask('')


@app.route('/')
def home():
  return 'Bot is alive!'


def run():
  port = int(os.environ.get('PORT', '8080'))
  app.run(host='0.0.0.0', port=port)


def keep_alive():
  t = threading.Thread(target=run, daemon=True)
  t.start()


keep_alive()  # 웹 서버 미리 실행

# --- 디스코드 봇 설정 ---
intents = discord.Intents.default()
client = discord.Client(intents=intents)
tree = app_commands.CommandTree(client)

KST = ZoneInfo('Asia/Seoul')
TEST_GUILD_ID = os.environ.get('TEST_GUILD_ID')
TEST_GUILD = discord.Object(id=int(TEST_GUILD_ID)) if TEST_GUILD_ID else None
if TEST_GUILD:
    DATA_FILE = os.environ.get('TEST_DATA_FILE', 'test-reservations.json')
else:
    DATA_FILE = os.environ.get('DATA_FILE', 'reservations.json')


def today_string():
  return datetime.now(KST).strftime('%Y-%m-%d')


def history_start():
  return (datetime.now(KST).date() - timedelta(days=29)).isoformat()
# (이 아래부터 기존의 load_reservations() 코드 그대로 유지)
# --- 데이터 저장 및 로드 함수 ---
def load_reservations():
  if os.path.exists(DATA_FILE):
    try:
      with open(DATA_FILE, 'r', encoding='utf-8') as f:
        data = json.load(f)
        if not isinstance(data, list):
          return []
        return [r for r in data if r.get('date', '') >= history_start()]
    except Exception:
      return []
  return []


def save_reservations(data):
  data_dir = os.path.dirname(DATA_FILE)
  if data_dir:
    os.makedirs(data_dir, exist_ok=True)
  temp_path = None
  try:
    with NamedTemporaryFile(mode='w', encoding='utf-8', dir=data_dir or '.', delete=False) as f:
      temp_path = f.name
      json.dump(data, f, ensure_ascii=False, indent=4)
    os.replace(temp_path, DATA_FILE)
  finally:
    if temp_path and os.path.exists(temp_path):
      os.unlink(temp_path)


def import_seed_reservations(data):
  seed_file = 'reservations.json'
  marker_file = f'{DATA_FILE}.seeded'

  # 로컬 실행에서는 DATA_FILE 자체가 seed 파일이므로 별도 이관이 필요 없다.
  if TEST_GUILD or os.path.abspath(DATA_FILE) == os.path.abspath(seed_file) or os.path.exists(marker_file):
    return data

  try:
    with open(seed_file, 'r', encoding='utf-8') as f:
      seeds = json.load(f)

    existing_ids = {r.get('id') for r in data}
    for seed in seeds:
      if seed.get('date', '') >= history_start() and seed.get('id') not in existing_ids:
        data.append(seed)

    with open(marker_file, 'w', encoding='utf-8') as f:
      f.write('done')
  except Exception as e:
    print(f'초기 예약 데이터 이관 중 오류 발생: {e}')

  return data


# ★ 함수 선언이 모두 끝난 후 실행!
reservations = load_reservations()
reservations = import_seed_reservations(reservations)
save_reservations(reservations)


def cleanup_reservations():
    cutoff = history_start()
    active = [r for r in reservations if r.get('date', '') >= cutoff]
    if len(active) != len(reservations):
        reservations[:] = active
        save_reservations(reservations)

# 시간 중복 체크 함수 (서버별 구분)
def check_overlap(guild_id, room, date, start_str, end_str, exclude=None):
    cleanup_reservations()
    try:
        new_start = datetime.strptime(f"{date} {start_str}", "%Y-%m-%d %H:%M")
        new_end = datetime.strptime(f"{date} {end_str}", "%Y-%m-%d %H:%M")
    except ValueError:
        return True, "⚠️ 날짜나 시간 형식이 올바르지 않습니다. (예: 2026-07-31 / 15:00)"

    if date < today_string():
        return True, f"⚠️ 오늘({today_string()}) 이후 날짜만 예약할 수 있습니다."

    if new_start >= new_end:
        return True, "⚠️ 종료 시간은 시작 시간보다 이후여야 합니다."

    for r in reservations:
        if r is exclude:
            continue
        if r.get("guild_id") == guild_id and r["room"] == room and r["date"] == date:
            existing_start = datetime.strptime(f"{r['date']} {r['start']}", "%Y-%m-%d %H:%M")
            existing_end = datetime.strptime(f"{r['date']} {r['end']}", "%Y-%m-%d %H:%M")

            if new_start < existing_end and new_end > existing_start:
                room_name = discord.utils.escape_markdown(r["room"][:100])
                booker = discord.utils.escape_markdown(r.get("user_name", "알 수 없음")[:100])
                purpose = discord.utils.escape_markdown(r.get("purpose", "기록 없음")[:500])
                return True, (
                    f"⚠️ **{room_name}**에 시간이 겹치는 예약이 있습니다.\n"
                    f"**일시**: {r['date']} {r['start']}~{r['end']}\n"
                    f"**예약자**: {booker}\n"
                    f"**사용 목적**: {purpose}"
                )

    return False, ""

# --- 회의실 예약 모달 (입력 폼) ---
def reservation_embed(reservation, title):
    embed = discord.Embed(title=title, color=discord.Color.green())
    embed.add_field(name="회의실", value=reservation["room"], inline=False)
    embed.add_field(
        name="일시",
        value=f"{reservation['date']} {reservation['start']}~{reservation['end']}",
        inline=False,
    )
    embed.add_field(name="예약자", value=f"<@{reservation['user_id']}>", inline=True)
    embed.add_field(name="목적", value=reservation["purpose"], inline=True)
    return embed


class RoomReservationModal(ui.Modal, title='회의실 예약'):
    room = ui.TextInput(label='회의실', placeholder='예: 회의실 A', default='회의실 A', required=True)
    date = ui.TextInput(label='날짜', placeholder='YYYY-MM-DD', required=True)
    start_time = ui.TextInput(label='시작 시간', placeholder='HH:MM (예: 15:00)', default='15:00', required=True)
    end_time = ui.TextInput(label='종료 시간', placeholder='HH:MM (예: 16:00)', default='16:00', required=True)
    purpose = ui.TextInput(label='사용 목적', placeholder='예: 주간 기획 회의', style=discord.TextStyle.paragraph, required=True, max_length=1024)

    def __init__(self, original=None, message=None):
        super().__init__(title='회의실 예약 변경' if original is not None else '회의실 예약')
        self.original = original
        self.message = message
        if original is None:
            self.date.default = today_string()
        else:
            self.room.default = original["room"]
            self.date.default = original["date"]
            self.start_time.default = original["start"]
            self.end_time.default = original["end"]
            self.purpose.default = original["purpose"]

    async def on_submit(self, interaction: discord.Interaction):
        guild_id = interaction.guild_id
        original = self.original
        if original is not None:
            if not any(r is original for r in reservations):
                await interaction.response.send_message(
                    "예약이 이미 변경되었거나 취소되었습니다. 예약 현황을 다시 확인해 주세요.",
                    ephemeral=True,
                )
                return
            if not can_cancel(interaction, original):
                await interaction.response.send_message("예약을 변경할 권한이 없습니다.", ephemeral=True)
                return

        is_overlapped, err_msg = check_overlap(
            guild_id, self.room.value, self.date.value, self.start_time.value, self.end_time.value,
            exclude=original,
        )

        if is_overlapped:
            await interaction.response.send_message(
                err_msg, ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
            )
            return

        fields = {
            "room": self.room.value,
            "date": self.date.value,
            "start": self.start_time.value,
            "end": self.end_time.value,
            "purpose": self.purpose.value
        }
        if original is not None:
            updated = {**original, **fields}
            next_reservations = [updated if r is original else r for r in reservations]
            try:
                save_reservations(next_reservations)
            except OSError as error:
                print(f'예약 변경 저장 실패: {error}')
                await interaction.response.send_message(
                    "변경을 저장하지 못했습니다. 기존 예약은 유지됩니다.", ephemeral=True
                )
                return
            reservations[:] = next_reservations
            await interaction.response.defer(ephemeral=True, thinking=True)
            try:
                await self.message.edit(embed=reservation_embed(updated, "✅ 회의실 예약 변경 완료"))
            except discord.HTTPException:
                await interaction.followup.send(
                    "예약은 변경됐지만 채팅 카드를 갱신하지 못했습니다. /회의실현황에서 확인해 주세요.",
                    ephemeral=True,
                )
            else:
                await interaction.followup.send("회의실 예약을 변경했습니다.", ephemeral=True)
            return

        res_id = uuid4().hex
        res_data = {
            "id": res_id,
            "guild_id": guild_id,
            "user_id": interaction.user.id,
            "user_name": interaction.user.display_name,
            **fields,
        }
        next_reservations = [*reservations, res_data]
        save_reservations(next_reservations)
        reservations[:] = next_reservations
        embed = reservation_embed(res_data, "✅ 회의실 예약 완료")

        # 4. 버튼 추가
        view = ui.View()
        btn_edit = ui.Button(label="예약 변경", style=discord.ButtonStyle.secondary, custom_id=f"edit_{res_id}")
        btn_cancel = ui.Button(label="예약 취소", style=discord.ButtonStyle.danger, custom_id=f"cancel_{res_id}")
        btn_status = ui.Button(label="예약 현황", style=discord.ButtonStyle.primary, custom_id="status_btn")

        view.add_item(btn_edit)
        view.add_item(btn_cancel)
        view.add_item(btn_status)

        await interaction.response.send_message(embed=embed, view=view)

# --- 봇 이벤트 및 명령어 ---
@client.event
async def on_ready():
    print(f'✅ {client.user} (으)로 로그인되었습니다!')
    try:
        if TEST_GUILD:
            tree.copy_global_to(guild=TEST_GUILD)
        synced = await tree.sync(guild=TEST_GUILD)
        print(f"✅ {len(synced)}개의 슬래시 명령어가 동기화되었습니다.")
    except Exception as e:
        print(f"동기화 중 오류 발생: {e}")

@tree.command(name="회의실예약", description="회의실 예약을 위한 입력 창을 엽니다.")
@app_commands.guild_only()
async def reserve_room(interaction: discord.Interaction):
    if TEST_GUILD and interaction.guild_id != TEST_GUILD.id:
        await interaction.response.send_message("테스트 서버에서만 사용할 수 있습니다.", ephemeral=True)
        return
    await interaction.response.send_modal(RoomReservationModal())

@tree.command(name="회의실현황", description="현재 서버의 회의실 예약 현황을 조회합니다.")
@app_commands.guild_only()
@app_commands.describe(날짜="오늘 또는 이후 날짜만 조회 (YYYY-MM-DD)", 페이지="조회할 페이지")
async def show_status(interaction: discord.Interaction, 날짜: str | None = None,
                      페이지: app_commands.Range[int, 1] = 1):
    await show_status_card(interaction, 날짜, 페이지)


def can_cancel(interaction, reservation):
    return (
        reservation["guild_id"] == interaction.guild_id
        and (reservation["user_id"] == interaction.user.id
             or interaction.permissions.administrator)
    )


CANCEL_OPTIONS_PER_MENU = 25
CANCEL_OPTIONS_PER_MODAL = 5 * CANCEL_OPTIONS_PER_MENU


class RoomCancellationModal(ui.Modal, title="회의실 예약 취소"):
    def __init__(self, day, page, entries, start, total):
        super().__init__()
        self.day = day
        self.page = page
        self.entries = entries
        self.menus = []
        for offset in range(0, len(entries), CANCEL_OPTIONS_PER_MENU):
            batch = entries[offset:offset + CANCEL_OPTIONS_PER_MENU]
            menu = ui.Select(
                placeholder="취소할 예약 선택",
                min_values=0,
                required=False,
                options=[
                    discord.SelectOption(
                        label=f"{r['date']} {r['start']}~{r['end']} {r['room']}"[:100],
                        value=str(index),
                    )
                    for index, r in enumerate(batch, offset)
                ],
            )
            first = start + offset + 1
            last = first + len(batch) - 1
            self.menus.append(menu)
            self.add_item(ui.Label(
                text=f"예약 {first}~{last} / {total}건 · 한 건만 선택",
                component=menu,
            ))

    async def on_submit(self, interaction):
        selected = [value for menu in self.menus for value in menu.values]
        if len(selected) != 1:
            await interaction.response.send_message(
                "취소할 예약을 한 건만 선택해 주세요.", ephemeral=True
            )
            return
        target = self.entries[int(selected[0])]
        if not any(r is target for r in reservations) or not can_cancel(interaction, target):
            await interaction.response.send_message("취소할 수 없는 예약입니다.", ephemeral=True)
            return
        remaining = [r for r in reservations if r is not target]
        save_reservations(remaining)
        reservations[:] = remaining
        await update_status_card(interaction, self.day, self.page)
        await interaction.followup.send("회의실 예약을 취소했습니다.", ephemeral=True)


class RoomStatusView(ui.View):
    def __init__(self, interaction, day, page, page_count, entries):
        super().__init__(timeout=900)
        self.day = day
        self.page = page
        self.previous_page.disabled = page == 1
        self.next_page.disabled = page == page_count
        self.cancel_reservation.disabled = not any(can_cancel(interaction, r) for r in entries)

    @ui.button(label="◀ 이전")
    async def previous_page(self, interaction, button):
        await update_status_card(interaction, self.day, self.page - 1)

    @ui.button(label="다음 ▶")
    async def next_page(self, interaction, button):
        await update_status_card(interaction, self.day, self.page + 1)

    @ui.button(label="예약 취소", style=discord.ButtonStyle.danger)
    async def cancel_reservation(self, interaction, button):
        entries = get_status_entries(interaction.guild_id, self.day)
        offset = (self.page - 1) * STATUS_PAGE_SIZE
        cancellable = [r for r in entries if can_cancel(interaction, r)]
        if not cancellable:
            await interaction.response.send_message("취소할 수 있는 예약이 없습니다.", ephemeral=True)
            return
        preceding = sum(can_cancel(interaction, r) for r in entries[:offset])
        # Keep every cancellable booking on the current status page in range.
        step = CANCEL_OPTIONS_PER_MODAL - STATUS_PAGE_SIZE
        start = min(preceding // step * step, max(0, len(cancellable) - CANCEL_OPTIONS_PER_MODAL))
        await interaction.response.send_modal(
            RoomCancellationModal(
                self.day, self.page, cancellable[start:start + CANCEL_OPTIONS_PER_MODAL],
                start, len(cancellable)
            )
        )


STATUS_PAGE_SIZE = 5


def get_status_entries(guild_id, day):
    cleanup_reservations()
    today = today_string()
    return sorted(
        (r for r in reservations
         if r.get("guild_id") == guild_id and r["date"] >= today
         and (day is None or r["date"] == day)),
        key=lambda r: (r["date"], r["start"], r["room"]),
    )


def status_page_count(entries):
    return max(1, (len(entries) + STATUS_PAGE_SIZE - 1) // STATUS_PAGE_SIZE)


def build_status_card(interaction, day, entries, page):
    page_count = status_page_count(entries)
    offset = (page - 1) * STATUS_PAGE_SIZE
    page_entries = entries[offset:offset + STATUS_PAGE_SIZE]
    heading = day or "오늘 및 예정 예약"
    embed = discord.Embed(
        title="회의실 예약 현황", description=heading, color=discord.Color.blue()
    )
    for r in page_entries:
        embed.add_field(
            name=f"{r['date']} · {r['start']}~{r['end']}",
            value=discord.utils.escape_markdown(
                f"{r['room'][:40]} · {r['user_name'][:30]}\n{r['purpose'][:100]}"
            ),
            inline=False,
        )
    if not page_entries:
        embed.description = f"{heading}\n등록된 예약이 없습니다."
    embed.set_footer(text=f"{page}/{page_count} 페이지 · 총 {len(entries)}건")
    return embed, RoomStatusView(interaction, day, page, page_count, entries)


async def update_status_card(interaction, day, page):
    entries = get_status_entries(interaction.guild_id, day)
    page = max(1, min(page, status_page_count(entries)))
    embed, view = build_status_card(interaction, day, entries, page)
    await interaction.response.edit_message(embed=embed, view=view)


async def show_status_card(interaction, day=None, page=1):
    if TEST_GUILD and interaction.guild_id != TEST_GUILD.id:
        await interaction.response.send_message("테스트 서버에서만 사용할 수 있습니다.", ephemeral=True)
        return
    if day is not None:
        try:
            valid_day = date.fromisoformat(day).isoformat() == day
        except ValueError:
            valid_day = False
        if not valid_day or day < today_string():
            await interaction.response.send_message(
                "오늘 또는 이후 날짜를 YYYY-MM-DD로 입력해 주세요.", ephemeral=True
            )
            return
    entries = get_status_entries(interaction.guild_id, day)
    page_count = status_page_count(entries)
    if page > page_count:
        await interaction.response.send_message(f"조회 가능한 마지막 페이지는 {page_count}입니다.", ephemeral=True)
        return
    embed, view = build_status_card(interaction, day, entries, page)
    await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

# 버튼 인터랙션 처리 (공개 취소 메시지 적용)
@client.event
async def on_interaction(interaction: discord.Interaction):
    if TEST_GUILD and interaction.guild_id != TEST_GUILD.id:
        return
    if interaction.type == discord.InteractionType.component:
        custom_id = interaction.data.get("custom_id", "")

        if custom_id == "status_btn":
            await show_status_card(interaction)

        elif custom_id.startswith("cancel_"):
            res_id = custom_id.replace("cancel_", "")
            target = next((r for r in reservations if r["id"] == res_id), None)

            if not target:
                await interaction.response.send_message("⚠️ 이미 취소되었거나 존재하지 않는 예약입니다.", ephemeral=True)
                return

            # 예약자 본인 또는 서버 관리자 권한 확인
            is_owner = (target["user_id"] == interaction.user.id)
            is_admin = interaction.user.guild_permissions.administrator

            if not (is_owner or is_admin):
                # 권한 오류 메시지는 나에게만 보임
                await interaction.response.send_message("❌ 본인의 예약만 취소할 수 있습니다!", ephemeral=True)
                return

            reservations.remove(target)
            save_reservations(reservations)
            
            # 📢 취소 안내 카드 (모든 사용자가 채널에서 볼 수 있음!)
            cancel_embed = discord.Embed(
                title="🗑️ 회의실 예약 취소",
                description=f"{interaction.user.mention} 님이 예약을 취소했습니다.",
                color=discord.Color.red()
            )
            cancel_embed.add_field(name="회의실", value=target['room'], inline=True)
            cancel_embed.add_field(name="일시", value=f"{target['date']} {target['start']}~{target['end']}", inline=True)
            
            # ephemeral 옵션을 제외하여 공개 메시지로 전송
            await interaction.response.send_message(embed=cancel_embed)

        elif custom_id.startswith("edit_"):
            res_id = custom_id.removeprefix("edit_")
            target = next((r for r in reservations if r["id"] == res_id), None)

            if not target:
                await interaction.response.send_message("⚠️ 이미 취소되었거나 존재하지 않는 예약입니다.", ephemeral=True)
                return

            if not can_cancel(interaction, target):
                await interaction.response.send_message("❌ 본인의 예약만 변경할 수 있습니다!", ephemeral=True)
                return

            await interaction.response.send_modal(RoomReservationModal(target, interaction.message))
import os

# Render 서버에 등록할 DISCORD_TOKEN 환경변수를 우선 읽어오고, 없으면 기존 토큰 사용
TOKEN = os.environ.get("DISCORD_TOKEN")

client.run(TOKEN)
