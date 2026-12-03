from dataclasses import dataclass, field
from math import hypot
from time import monotonic

RECENT_ATTACK_TIMEOUT = 10.0


@dataclass(frozen=True, slots=True)
class Position:
    x: int
    y: int
    z: int

    def distance(self, other: "Position") -> float:
        return hypot(self.x - other.x, self.y - other.y)

    def coordinates(self) -> tuple[int, int, int]:
        return self.x, self.y, self.z


@dataclass(slots=True)
class Character:
    object_id: int
    name: str
    position: Position
    level: int
    hp: int
    max_hp: int
    mp: int
    max_mp: int
    experience: int | None = None


@dataclass(frozen=True, slots=True)
class MonsterBehavior:
    aggro: bool | None = None
    aggro_range: int | None = None
    social: bool | None = None
    social_range: int | None = None


@dataclass(slots=True)
class Npc:
    object_id: int
    display_id: int
    position: Position
    attackable: bool
    dead: bool = False
    name: str = ""
    level: int | None = None
    behavior: MonsterBehavior | None = None


@dataclass(frozen=True, slots=True)
class Drop:
    object_id: int
    item_id: int
    position: Position
    count: int
    source_id: int


@dataclass(frozen=True, slots=True)
class CombatSkill:
    skill_id: int
    name: str
    level: int
    mp_cost: int | None
    cast_range: int | None


@dataclass(frozen=True, slots=True)
class SkillConditions:
    enemy_hp_above: int | None = None
    player_mp_above: int | None = None

    def allows(self, target_health: tuple[int, int] | None, character: Character) -> bool:
        if self.enemy_hp_above is not None:
            if target_health is None:
                return False

            hp, max_hp = target_health
            if max_hp <= 0 or hp * 100 <= max_hp * self.enemy_hp_above:
                return False

        return (self.player_mp_above is None or (character.max_mp > 0
                and character.mp * 100 > character.max_mp * self.player_mp_above))


@dataclass(frozen=True, slots=True)
class BowAttack:
    target_id: int
    canceled: bool = False


@dataclass(slots=True)
class World:
    character: Character
    npcs: dict[int, Npc] = field(default_factory=dict)
    drops: dict[int, Drop] = field(default_factory=dict)
    inventory: dict[int, tuple[int, int]] = field(default_factory=dict)
    inventory_names: dict[int, str] = field(default_factory=dict)
    deaths: dict[int, int] = field(default_factory=dict)
    pickups: set[int] = field(default_factory=set)
    attacks: dict[int, int] = field(default_factory=dict)
    other_hits: dict[int, int] = field(default_factory=dict)
    attack_attempts: dict[int, int] = field(default_factory=dict)
    attack_ready_at: float = 0.0
    attack_cycle: int = 0
    target_id: int | None = None
    sitting: bool = False
    incoming_attacks: dict[int, float] = field(default_factory=dict)
    other_player_attacks: dict[int, float] = field(default_factory=dict)
    combat_skills: dict[int, CombatSkill] | None = None
    skill_ready_at: dict[int, float] = field(default_factory=dict)
    skill_cycle: int = 0
    target_health: tuple[int, int] | None = None
    ranged_weapon: bool | None = None
    bow_attack: BowAttack | None = None
    combat_busy: bool = False
    active_buffs: set[int] = field(default_factory=set)
    human_check_pending: bool = False

    def record_attack(self, attacker: int, target: int, hit: bool, *, other_player: bool = False) -> None:
        if attacker == self.character.object_id:
            self.attack_attempts[target] = self.attack_attempts.get(target, 0) + 1

            if hit:
                self.attacks[target] = self.attacks.get(target, 0) + 1
        elif target == self.character.object_id:
            npc = self.npcs.get(attacker)
            if npc is not None and not npc.dead and self.character.hp > 0:
                self.incoming_attacks[attacker] = monotonic()
        elif target in self.npcs:
            if hit:
                self.other_hits[target] = self.other_hits.get(target, 0) + 1

            if other_player or (hit and attacker not in self.npcs):
                self.mark_target_contested(target)

    def mark_target_contested(self, object_id: int) -> None:
        npc = self.npcs.get(object_id)
        if npc is not None and not npc.dead:
            self.other_player_attacks[object_id] = monotonic()

    def should_yield_target(self, object_id: int) -> bool:
        cutoff = monotonic() - RECENT_ATTACK_TIMEOUT

        return (self.other_player_attacks.get(object_id, float("-inf")) > cutoff
                and self.incoming_attacks.get(object_id, float("-inf")) <= cutoff)

    def recent_attackers(self) -> tuple[Npc, ...]:
        cutoff = monotonic() - RECENT_ATTACK_TIMEOUT
        attackers = []

        for object_id, attacked_at in tuple(self.incoming_attacks.items()):
            npc = self.npcs.get(object_id)
            if npc is None or npc.dead or attacked_at <= cutoff:
                self.incoming_attacks.pop(object_id)
            else:
                attackers.append(npc)

        return tuple(attackers)

    def remove_npc(self, object_id: int) -> None:
        self.npcs.pop(object_id, None)
        self.incoming_attacks.pop(object_id, None)
        self.other_player_attacks.pop(object_id, None)

        if self.target_id == object_id:
            self.target_id = None
            self.target_health = None

        if self.bow_attack is not None and self.bow_attack.target_id == object_id:
            self.bow_attack = None

    def add_npc(self, npc: Npc) -> None:
        object_id = npc.object_id
        previous = self.npcs.get(object_id)

        if previous is None or previous.display_id != npc.display_id or (previous.dead and not npc.dead):
            self.attacks.pop(object_id, None)
            self.attack_attempts.pop(object_id, None)
            self.other_hits.pop(object_id, None)
            self.incoming_attacks.pop(object_id, None)
            self.other_player_attacks.pop(object_id, None)

        self.npcs[object_id] = npc

    def count_item(self, item_id: int) -> int:
        return sum(count for current_id, count in self.inventory.values() if current_id == item_id)
