#!/usr/bin/env python3
"""Verify ISO/IEC 21838-2 BFO-2020 Common Logic axioms against 21838-2/model/model.cl.

Zero third-party dependencies. Parses the 13 core Common Logic modules (329 unique
bracketed axioms; excludes temporalized-relations.cl unless --include-temporalized is passed),
closes the explicitly asserted ground extension in model.cl over the 20 defined inverse
predicates (12 binary, 8 ternary) given in those axioms, evaluates every quantified sentence
with relational-join domain narrowing and alpha-shadowing safety, and optionally runs 4 planted
model-corruption falsifiers via --self-test.
"""
from __future__ import annotations

import argparse
import copy
import itertools
import json
import re
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

CL_KEYWORDS = frozenset({
    "forall", "exists", "and", "or", "not", "if", "iff", "=",
    "cl:comment", "cl:ttl", "cl:text", "cl:outdiscourse", "cl:imports",
    "cl-comment", "cl-text", "cl-imports", "cl-module",
})

# Normative 20 inverse predicate equivalences from ISO/IEC 21838-2 core CLIF modules:
#   (arity, pred_a, pred_b)
BINARY_INVERSES: tuple[tuple[str, str], ...] = (
    ("history-of", "has-history"),
    ("occurrent-part-of", "has-occurrent-part"),
    ("proper-occurrent-part-of", "has-proper-occurrent-part"),
    ("precedes", "preceded-by"),
    ("occurs-in", "environs"),
    ("inheres-in", "bearer-of"),
    ("realizes", "has-realization"),
    ("specifically-depends-on", "specifically-depended-on-by"),
    ("has-last-instant", "last-instant-of"),
    ("has-first-instant", "first-instant-of"),
    ("temporal-part-of", "has-temporal-part"),
    ("proper-temporal-part-of", "has-proper-temporal-part"),
)

TERNARY_INVERSES: tuple[tuple[str, str], ...] = (
    ("continuant-part-of", "has-continuant-part"),
    ("proper-continuant-part-of", "has-proper-continuant-part"),
    ("concretizes", "is-concretized-by"),
    ("generically-depends-on", "is-carrier-of"),
    ("member-part-of", "has-member-part"),
    ("participates-in", "has-participant"),
    ("located-in", "location-of"),
    ("has-material-basis", "material-basis-of"),
)


def tokenize_cl(src: str) -> list[str]:
    tokens: list[str] = []
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c.isspace():
            i += 1
        elif c == ";":
            while i < n and src[i] != "\n":
                i += 1
        elif c in ("(", ")"):
            tokens.append(c)
            i += 1
        elif c in ("'", '"'):
            q = c
            j = i + 1
            buf = [q]
            while j < n:
                ch = src[j]
                buf.append(ch)
                if ch == "\\" and j + 1 < n:
                    j += 1
                    buf.append(src[j])
                elif ch == q:
                    j += 1
                    break
                j += 1
            tokens.append("".join(buf))
            i = j
        else:
            j = i
            while j < n and (not src[j].isspace()) and src[j] not in ("(", ")", ";"):
                j += 1
            tokens.append(src[i:j])
            i = j
    return tokens


def parse_cl_all(src: str) -> list[Any]:
    toks = tokenize_cl(src)
    pos = 0

    def read_one() -> Any:
        nonlocal pos
        tok = toks[pos]
        pos += 1
        if tok == "(":
            arr = []
            while pos < len(toks) and toks[pos] != ")":
                arr.append(read_one())
            if pos >= len(toks):
                raise ValueError("Unclosed '(' in CLIF file")
            pos += 1
            return arr
        if tok == ")":
            raise ValueError("Unexpected ')' in CLIF file")
        return tok

    out = []
    while pos < len(toks):
        out.append(read_one())
    return out


def extract_axioms_and_facts(
    node: Any,
    out_axioms: list[tuple[str, str, Any]],
    out_facts: list[Any],
) -> None:
    if not isinstance(node, list) or not node:
        return
    head = node[0]
    if head in ("cl:comment", "cl-comment"):
        comment_str = node[1] if len(node) >= 2 and isinstance(node[1], str) else ""
        m = re.search(r"\[([a-z0-9-]+)\]", comment_str)
        for sub in node[2:]:
            if m and isinstance(sub, list) and sub and sub[0] not in ("cl:ttl", "cl:text", "cl-text"):
                out_axioms.append((m.group(1), comment_str.strip("'\""), sub))
            else:
                extract_axioms_and_facts(sub, out_axioms, out_facts)
    elif head in ("cl:ttl", "cl:text", "cl-text"):
        start = 2 if head == "cl:ttl" else 1
        for sub in node[start:]:
            extract_axioms_and_facts(sub, out_axioms, out_facts)
    elif head in ("cl:outdiscourse", "cl:imports", "cl-imports"):
        return
    elif head in ("forall", "exists", "and", "or", "if", "iff", "not"):
        out_axioms.append(("unlabeled", "", node))
    else:
        out_facts.append(node)


def close_inverse_relations(rels: dict[str, set[tuple[str, ...]]]) -> dict[str, set[tuple[str, ...]]]:
    closed: dict[str, set[tuple[str, ...]]] = {k: set(v) for k, v in rels.items()}
    for pa, pb in BINARY_INVERSES:
        for (x, y) in list(closed.get(pa, ())):
            closed.setdefault(pb, set()).add((y, x))
        for (y, x) in list(closed.get(pb, ())):
            closed.setdefault(pa, set()).add((x, y))
    for pa, pb in TERNARY_INVERSES:
        for (a, b, t) in list(closed.get(pa, ())):
            closed.setdefault(pb, set()).add((b, a, t))
        for (b, a, t) in list(closed.get(pb, ())):
            closed.setdefault(pa, set()).add((a, b, t))
    return closed


class FiniteStructure:
    def __init__(self, domain: set[str], relations: dict[str, set[tuple[str, ...]]]):
        self.domain = sorted(domain)
        self.relations = {k: set(v) for k, v in relations.items()}

    def eval_formula(self, node: Any, env: dict[str, str]) -> bool:
        head = node[0]
        if head == "and":
            return all(self.eval_formula(sub, env) for sub in node[1:])
        if head == "or":
            return any(self.eval_formula(sub, env) for sub in node[1:])
        if head == "not":
            return not self.eval_formula(node[1], env)
        if head == "if":
            return (not self.eval_formula(node[1], env)) or self.eval_formula(node[2], env)
        if head == "iff":
            return self.eval_formula(node[1], env) == self.eval_formula(node[2], env)
        if head == "=":
            return env.get(node[1], node[1]) == env.get(node[2], node[2])
        if head == "forall":
            bvars = [v[0] if isinstance(v, list) else v for v in node[1]]
            clean_env = {k: v for k, v in env.items() if k not in set(bvars)}
            return self._eval_forall(bvars, node[2], clean_env)
        if head == "exists":
            bvars = [v[0] if isinstance(v, list) else v for v in node[1]]
            clean_env = {k: v for k, v in env.items() if k not in set(bvars)}
            return self._eval_exists(bvars, node[2], clean_env)
        args = tuple(env.get(a, a) for a in node[1:])
        return args in self.relations.get(head, ())

    def _extract_pos_atoms(self, f: Any) -> list[list[str]]:
        if not isinstance(f, list) or not f:
            return []
        if f[0] == "and":
            out: list[list[str]] = []
            for s in f[1:]:
                out.extend(self._extract_pos_atoms(s))
            return out
        if isinstance(f[0], str) and f[0] not in CL_KEYWORDS and all(isinstance(x, str) for x in f[1:]):
            return [f]
        return []

    def _candidate_domains(
        self, bvars: list[str], pos_atoms: list[list[str]], env: dict[str, str]
    ) -> list[tuple[str, ...]] | None:
        bset = set(bvars)
        if not pos_atoms:
            return None
        scored = []
        for atom in pos_atoms:
            pred = atom[0]
            if pred in CL_KEYWORDS:
                continue
            if any((a in bset and a not in env) for a in atom[1:]):
                scored.append((len(self.relations.get(pred, ())), atom))
        if not scored:
            return None
        scored.sort(key=lambda x: x[0])

        partial_envs: list[dict[str, str]] = [dict(env)]
        bound_now = set(env.keys())
        used_atoms: set[int] = set()

        while len(bound_now & bset) < len(bset):
            best_idx = None
            best_tuples = None
            for idx, (_sz, atom) in enumerate(scored):
                if idx in used_atoms:
                    continue
                if any((a in bset and a not in bound_now) for a in atom[1:]):
                    best_idx = idx
                    best_tuples = self.relations.get(atom[0], set())
                    break
            if best_idx is None or best_tuples is None:
                break
            used_atoms.add(best_idx)
            atom = scored[best_idx][1]
            next_envs: list[dict[str, str]] = []
            for penv in partial_envs:
                for tup in best_tuples:
                    if len(tup) != len(atom) - 1:
                        continue
                    ok = True
                    cand = None
                    for pat_arg, val in zip(atom[1:], tup):
                        cur = penv.get(pat_arg)
                        if cur is not None:
                            if cur != val:
                                ok = False
                                break
                        elif pat_arg in bset:
                            if cand is None:
                                cand = dict(penv)
                            if pat_arg in cand and cand[pat_arg] != val:
                                ok = False
                                break
                            cand[pat_arg] = val
                        else:
                            if pat_arg != val:
                                ok = False
                                break
                    if ok:
                        next_envs.append(cand if cand is not None else penv)
            partial_envs = next_envs
            for a in atom[1:]:
                if a in bset:
                    bound_now.add(a)
            if not partial_envs:
                return []

        remaining = [v for v in bvars if v not in bound_now]
        out: list[tuple[str, ...]] = []
        if not remaining:
            for penv in partial_envs:
                out.append(tuple(penv[v] for v in bvars))
        else:
            for penv in partial_envs:
                for prod in itertools.product(self.domain, repeat=len(remaining)):
                    tmp = dict(penv)
                    for rv, val in zip(remaining, prod):
                        tmp[rv] = val
                    out.append(tuple(tmp[v] for v in bvars))
        return out

    def _eval_forall(self, bvars: list[str], body: Any, env: dict[str, str]) -> bool:
        while isinstance(body, list) and body and body[0] == "forall":
            more = [v[0] if isinstance(v, list) else v for v in body[1]]
            bset_m = set(more)
            env = {k: v for k, v in env.items() if k not in bset_m}
            # Alpha-preserve earlier shadowed vars? Deduplicate keeping innermost binding
            bvars = [v for v in bvars if v not in bset_m] + more
            body = body[2]
        if isinstance(body, list) and body:
            if body[0] == "and":
                return all(self._eval_forall(bvars, sub, env) for sub in body[1:])
            if body[0] == "not" and len(body) == 2:
                return self._eval_forall(bvars, ["if", body[1], ["=", "__f__", "__t__"]], env)
            if body[0] == "iff" and len(body) == 3:
                return (
                    self._eval_forall(bvars, ["if", body[1], body[2]], env)
                    and self._eval_forall(bvars, ["if", body[2], body[1]], env)
                )
            if body[0] == "or":
                neg_atoms = [
                    s[1] for s in body[1:]
                    if isinstance(s, list) and len(s) == 2 and s[0] == "not" and isinstance(s[1], list)
                ]
                rest = [
                    s for s in body[1:]
                    if not (isinstance(s, list) and len(s) == 2 and s[0] == "not" and isinstance(s[1], list))
                ]
                if neg_atoms:
                    ant = neg_atoms[0] if len(neg_atoms) == 1 else ["and", *neg_atoms]
                    conseq = rest[0] if len(rest) == 1 else (["or", *rest] if rest else ["=", "__f__", "__t__"])
                    return self._eval_forall(bvars, ["if", ant, conseq], env)
            if body[0] == "if" and isinstance(body[2], list) and body[2] and body[2][0] == "if":
                return self._eval_forall(bvars, ["if", ["and", body[1], body[2][1]], body[2][2]], env)
            if body[0] == "if" and isinstance(body[1], list) and body[1]:
                ant, conseq = body[1], body[2]
                if ant[0] == "or":
                    return all(self._eval_forall(bvars, ["if", branch, conseq], env) for branch in ant[1:])
                if ant[0] == "exists":
                    evars = [v[0] if isinstance(v, list) else v for v in ant[1]]
                    alpha_map = {v: f"__h_{len(bvars)}_{idx}_{v}" for idx, v in enumerate(evars)}
                    new_body = _subst_free(ant[2], alpha_map)
                    return self._eval_forall(list(bvars) + [alpha_map[v] for v in evars], ["if", new_body, conseq], env)
                if ant[0] == "and":
                    for idx_c, conj in enumerate(ant[1:]):
                        if isinstance(conj, list) and conj and conj[0] == "or":
                            others = [c for k, c in enumerate(ant[1:]) if k != idx_c]
                            return all(
                                self._eval_forall(bvars, ["if", ["and", br, *others], conseq], env)
                                for br in conj[1:]
                            )
                        if isinstance(conj, list) and conj and conj[0] == "exists":
                            evars = [v[0] if isinstance(v, list) else v for v in conj[1]]
                            alpha_map = {v: f"__h_{len(bvars)}_{idx}_{v}" for idx, v in enumerate(evars)}
                            new_body = _subst_free(conj[2], alpha_map)
                            others = [c for k, c in enumerate(ant[1:]) if k != idx_c]
                            return self._eval_forall(
                                list(bvars) + [alpha_map[v] for v in evars], ["if", ["and", new_body, *others], conseq], env
                            )
                pos_atoms = self._extract_pos_atoms(ant)
                cands = self._candidate_domains(bvars, pos_atoms, env)
                if cands is not None:
                    for tup in cands:
                        nenv = dict(env)
                        for v, val in zip(bvars, tup):
                            nenv[v] = val
                        if self.eval_formula(ant, nenv) and not self.eval_formula(conseq, nenv):
                            return False
                    return True
        for tup in itertools.product(self.domain, repeat=len(bvars)):
            nenv = dict(env)
            for v, val in zip(bvars, tup):
                nenv[v] = val
            if not self.eval_formula(body, nenv):
                return False
        return True

    def _eval_exists(self, bvars: list[str], body: Any, env: dict[str, str]) -> bool:
        while isinstance(body, list) and body and body[0] == "exists":
            more = [v[0] if isinstance(v, list) else v for v in body[1]]
            bset_m = set(more)
            env = {k: v for k, v in env.items() if k not in bset_m}
            bvars = [v for v in bvars if v not in bset_m] + more
            body = body[2]
        if isinstance(body, list) and body and body[0] == "or":
            return any(self._eval_exists(bvars, br, env) for br in body[1:])
        pos_atoms = self._extract_pos_atoms(body)
        cands = self._candidate_domains(bvars, pos_atoms, env)
        if cands is not None:
            for tup in cands:
                nenv = dict(env)
                for v, val in zip(bvars, tup):
                    nenv[v] = val
                if self.eval_formula(body, nenv):
                    return True
            return False
        for tup in itertools.product(self.domain, repeat=len(bvars)):
            nenv = dict(env)
            for v, val in zip(bvars, tup):
                nenv[v] = val
            if self.eval_formula(body, nenv):
                return True
        return False

    def antecedent_inhabited(self, node: Any) -> bool:
        bvars: list[str] = []
        body = node
        while isinstance(body, list) and body and body[0] == "forall":
            more = [v[0] if isinstance(v, list) else v for v in body[1]]
            bvars = [v for v in bvars if v not in set(more)] + more
            body = body[2]
        if not (isinstance(body, list) and body and body[0] == "if"):
            return True
        return not self._eval_forall(bvars, ["if", body[1], ["=", "__f__", "__t__"]], {})


def _subst_free(node: Any, subst: dict[str, str]) -> Any:
    if not subst:
        return node
    if isinstance(node, str):
        return subst.get(node, node)
    if not isinstance(node, list) or not node:
        return node
    head = node[0]
    if head in ("forall", "exists"):
        bvars = {v[0] if isinstance(v, list) else v for v in node[1]}
        inner = {k: v for k, v in subst.items() if k not in bvars}
        return [head, node[1], _subst_free(node[2], inner)]
    return [head] + [_subst_free(sub, subst) for sub in node[1:]]


def load_structure(model_path: Path, apply_inverse_closure: bool = True) -> FiniteStructure:
    trees = parse_cl_all(model_path.read_text(encoding="utf-8"))
    axs: list[Any] = []
    facts: list[Any] = []
    for t in trees:
        extract_axioms_and_facts(t, axs, facts)
    domain: set[str] = set()
    rels: dict[str, set[tuple[str, ...]]] = defaultdict(set)
    for f in facts:
        if isinstance(f, list) and f and isinstance(f[0], str):
            if f[0] == "not":
                continue
            args = tuple(str(x) for x in f[1:])
            rels[f[0]].add(args)
            for a in args:
                domain.add(a)
    if apply_inverse_closure:
        rels = close_inverse_relations(rels)
    return FiniteStructure(domain, rels)


def verify_repository(bfo_root: Path, include_temporalized: bool = False) -> dict[str, Any]:
    cl_dir = bfo_root / "21838-2" / "common-logic"
    model_path = bfo_root / "21838-2" / "model" / "model.cl"
    if not cl_dir.is_dir() or not model_path.is_file():
        raise FileNotFoundError(f"Expected 21838-2/common-logic and 21838-2/model/model.cl under {bfo_root}")

    cl_files = sorted(cl_dir.glob("*.cl"))
    if not include_temporalized:
        cl_files = [p for p in cl_files if p.name != "temporalized-relations.cl"]

    all_axioms: dict[str, tuple[str, str, Any]] = {}
    per_module: dict[str, dict[str, Any]] = {}
    for fp in cl_files:
        trees = parse_cl_all(fp.read_text(encoding="utf-8"))
        axs: list[tuple[str, str, Any]] = []
        facts: list[Any] = []
        for t in trees:
            extract_axioms_and_facts(t, axs, facts)
        per_module[fp.name] = {"declaredAxioms": len(axs), "passed": 0, "failed": [], "vacuousAntecedent": []}
        for aid, desc, form in axs:
            if aid not in all_axioms:
                all_axioms[aid] = (fp.name, desc, form)

    t0 = time.perf_counter()
    model = load_structure(model_path, apply_inverse_closure=True)
    passed: list[str] = []
    failed: list[dict[str, str]] = []
    vacuous: list[dict[str, str]] = []

    for aid, (mod_name, desc, form) in sorted(all_axioms.items()):
        if model.eval_formula(form, {}):
            passed.append(aid)
            per_module[mod_name]["passed"] += 1
            if not model.antecedent_inhabited(form):
                vacuous.append({"id": aid, "module": mod_name})
                per_module[mod_name]["vacuousAntecedent"].append(aid)
        else:
            item = {"id": aid, "module": mod_name, "description": desc[:100]}
            failed.append(item)
            per_module[mod_name]["failed"].append(aid)

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "bfoRoot": str(bfo_root),
        "modulesChecked": len(cl_files),
        "includedTemporalizedBridge": include_temporalized,
        "uniqueAxioms": len(all_axioms),
        "passedCount": len(passed),
        "failedCount": len(failed),
        "failed": failed,
        "vacuousAntecedentCount": len(vacuous),
        "vacuousAntecedents": vacuous,
        "domainSize": len(model.domain),
        "relationsPopulated": len(model.relations),
        "elapsedMs": elapsed_ms,
        "perModule": per_module,
        "allAxioms": all_axioms,
        "model": model,
    }


def run_self_test(bfo_root: Path, receipt: dict[str, Any]) -> dict[str, bool]:
    all_axioms = receipt["allAxioms"]
    model: FiniteStructure = receipt["model"]

    # Falsifier 1: Typed role breach (spatial-region 'space' participating in process 'proc' at '0dt')
    m1 = FiniteStructure(set(model.domain), copy.deepcopy(model.relations))
    m1.relations["participates-in"].add(("space", "proc", "0dt"))
    f1 = not m1.eval_formula(all_axioms["ild-2"][2], {})

    # Falsifier 2: Mereological sort breach (spatial-region 'space' made continuant-part-of 'me')
    m2 = FiniteStructure(set(model.domain), copy.deepcopy(model.relations))
    m2.relations["continuant-part-of"].add(("space", "me", "0dt"))
    f2 = not m2.eval_formula(all_axioms["kbr-2"][2], {})

    # Falsifier 3: Ex-falso vacuous implication caught by antecedent_inhabited()
    vac_ast = parse_cl_all(
        "(forall (x t) (if (and (instance-of x continuant t) (instance-of x occurrent t)) (participates-in t t t)))"
    )[0]
    f3 = model.eval_formula(vac_ast, {}) and (not model.antecedent_inhabited(vac_ast))

    # Falsifier 4: Inverse-closure omission caught on [eld-1] (if continuant-part-of added without has-continuant-part)
    m4 = FiniteStructure(set(model.domain), copy.deepcopy(model.relations))
    m4.relations["continuant-part-of"].add(("me", "me3", "0dt"))
    f4 = not m4.eval_formula(all_axioms["eld-1"][2], {})

    return {
        "F1_spatial_region_participation_breach_caught": f1,
        "F2_mereology_sort_breach_caught": f2,
        "F3_ex_falso_vacuous_antecedent_caught": f3,
        "F4_inverse_closure_omission_caught": f4,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify ISO/IEC 21838-2 BFO-2020 CLIF axioms against model.cl")
    parser.add_argument("--bfo-root", default=".", help="Path to BFO-2020 repo root containing 21838-2/")
    parser.add_argument("--include-temporalized", action="store_true", help="Include temporalized-relations.cl")
    parser.add_argument("--self-test", action="store_true", help="Run 4 planted model-corruption falsifiers")
    parser.add_argument("--json-out", help="Optional path to write JSON verification receipt")
    args = parser.parse_args(argv)

    res = verify_repository(Path(args.bfo_root).resolve(), include_temporalized=args.include_temporalized)
    falsifiers: dict[str, bool] = {}
    if args.self_test:
        falsifiers = run_self_test(Path(args.bfo_root).resolve(), res)

    summary = {k: v for k, v in res.items() if k not in ("allAxioms", "model")}
    if args.self_test:
        summary["selfTestFalsifiers"] = falsifiers

    print(
        f"BFO-2020 model.cl check: {summary['passedCount']}/{summary['uniqueAxioms']} axioms passed "
        f"(failed={summary['failedCount']}, vacuous_antecedent={summary['vacuousAntecedentCount']}, "
        f"elapsed={summary['elapsedMs']}ms)"
    )
    if args.self_test:
        print(f"BFO-2020 self-test falsifiers: {sum(1 for v in falsifiers.values() if v)}/{len(falsifiers)} caught -> {falsifiers}")

    if args.json_out:
        out_p = Path(args.json_out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_bytes((json.dumps(summary, indent=2) + "\n").encode("utf-8"))

    ok = (summary["failedCount"] == 0) and (not args.self_test or all(falsifiers.values()))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
