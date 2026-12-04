"""A modernised service (Spring Boot, JPA): an @Entity's table, a Spring Data repository's queries (declared, derived,
@Query native and JPQL, @Modifying) and the CRUD methods it inherits, and EntityManager calls, read and write tables
like iBatis SQL does, so tables, drift and ownership see the modernised code."""

from sqlalchemy import select

from codebrain import indexer
from codebrain.db import Edge, Node, Repo, Snapshot, session
from codebrain.parse_java import parse_java, snake_table
from conftest import commit, git

P = "src/main/java/com/acme/loan"
FILES = {
    f"{P}/domain/LoanApplication.java": """package com.acme.loan.domain;

import javax.persistence.*;

@Entity
public class LoanApplication {
    @Id private Long id;
    private String status;
    @ManyToMany
    @JoinTable(name = "LOAN_APPLICANT", joinColumns = @JoinColumn(name = "LOAN_ID"))
    private java.util.Set<Applicant> applicants;
}
""",
    f"{P}/domain/Applicant.java": """package com.acme.loan.domain;

import jakarta.persistence.Entity;
import jakarta.persistence.Table;

@Entity(name = "Person")
@Table(name = "CUST_APPLICANT")
public class Applicant {
    private Long id;
}
""",
    f"{P}/repo/LoanApplicationRepository.java": """package com.acme.loan.repo;

import com.acme.loan.domain.LoanApplication;
import org.springframework.data.jpa.repository.*;
import java.util.List;

public interface LoanApplicationRepository extends JpaRepository<LoanApplication, Long> {
    List<LoanApplication> findByStatus(String status);

    long deleteByStatus(String status);

    @Query(value = "SELECT * FROM LOAN_AUDIT WHERE LOAN_ID = ?1", nativeQuery = true)
    List<Object[]> audit(Long id);

    @Modifying
    @Query("update LoanApplication l set l.status = 'CLOSED' where l.id = :id")
    int close(Long id);

    @Query("select a from Person a join LoanApplication l where l.id = :id")
    List<Object> applicants(Long id);
}
""",
    f"{P}/service/LoanService.java": """package com.acme.loan.service;

import com.acme.loan.domain.Applicant;
import com.acme.loan.domain.LoanApplication;
import com.acme.loan.repo.LoanApplicationRepository;
import javax.persistence.EntityManager;

public class LoanService {
    private final LoanApplicationRepository repository;
    private EntityManager entityManager;

    public LoanService(LoanApplicationRepository repository) { this.repository = repository; }

    public LoanApplication create(LoanApplication loan) {
        return repository.save(loan);
    }

    public LoanApplication get(Long id) {
        return repository.findById(id).orElseThrow();
    }

    public java.util.List<LoanApplication> pending() {
        return repository.findByStatus("PENDING");
    }

    public void addApplicant(Applicant applicant) {
        entityManager.persist(applicant);
    }

    public Applicant applicant(Long id) {
        return entityManager.find(Applicant.class, id);
    }

    public long count() {
        return entityManager.createQuery("select count(l) from LoanApplication l", Long.class).getSingleResult();
    }
}
""",
}


def _index(tmp_path):
    repo = tmp_path / "loan-service"
    repo.mkdir()
    git(repo, "init", "-q")
    sha = commit(repo, FILES, "the modernised loan service")
    indexer.add_repo("p", "loan-svc", str(repo), "service", domain="loan")
    indexer.index("p", "loan-svc", sha)
    with session() as s:
        snap = s.execute(select(Snapshot).join(Repo, Repo.id == Snapshot.repo_pk)
                         .where(Repo.repo_id == "loan-svc")).scalar()
        edges = list(s.execute(select(Edge).where(Edge.snapshot_id == snap.id)).scalars())
        ids = {e.src for e in edges} | {e.dst for e in edges}
        nodes = {n.id: n for n in s.execute(select(Node).where(Node.id.in_(ids))).scalars()}
        return [(nodes[e.src], e.kind, nodes[e.dst]) for e in edges]


def _tables(edges, method: str) -> dict[str, set[str]]:
    """What a method reads and writes, through the statements it runs (and the repository methods it calls)."""
    out = {"reads": set(), "writes": set()}
    starts = {n.id for n, _, _ in edges if n.kind == "method" and n.name == method}
    reached, todo = set(starts), list(starts)
    while todo:
        at = todo.pop()
        for src, kind, dst in edges:
            if src.id != at:
                continue
            if kind in ("calls", "executes") and dst.id not in reached:
                reached.add(dst.id)
                todo.append(dst.id)
            elif kind in out:
                out[kind].add(dst.fqn)
    return out


def test_repositories_and_the_entity_manager_read_and_write_the_entities_tables(tmp_path):
    edges = _index(tmp_path)
    assert _tables(edges, "LoanService.create") == {"reads": set(),
                                                     "writes": {"LOAN_APPLICATION", "LOAN_APPLICANT"}}
    assert _tables(edges, "LoanService.get") == {"reads": {"LOAN_APPLICATION"}, "writes": set()}
    assert _tables(edges, "LoanService.pending") == {"reads": {"LOAN_APPLICATION"}, "writes": set()}
    assert _tables(edges, "LoanService.addApplicant") == {"reads": set(), "writes": {"CUST_APPLICANT"}}
    assert _tables(edges, "LoanService.applicant") == {"reads": {"CUST_APPLICANT"}, "writes": set()}
    assert _tables(edges, "LoanService.count") == {"reads": {"LOAN_APPLICATION"}, "writes": set()}
    # declared queries: native SQL names its tables, JPQL its entities (Person is Applicant's entity name)
    assert _tables(edges, "LoanApplicationRepository.audit")["reads"] == {"LOAN_AUDIT"}
    assert _tables(edges, "LoanApplicationRepository.close")["writes"] >= {"LOAN_APPLICATION"}
    assert _tables(edges, "LoanApplicationRepository.applicants")["reads"] == {"CUST_APPLICANT", "LOAN_APPLICATION"}
    assert _tables(edges, "LoanApplicationRepository.deleteByStatus")["writes"] >= {"LOAN_APPLICATION"}


def test_the_parser_names_entities_and_repositories():
    parsed = parse_java(f"{P}/repo/LoanApplicationRepository.java",
                        FILES[f"{P}/repo/LoanApplicationRepository.java"].encode())
    repo = next(n for n in parsed.nodes if n.kind == "interface")
    assert repo.attrs["repository_entity"] == "LoanApplication"
    parsed = parse_java(f"{P}/domain/LoanApplication.java", FILES[f"{P}/domain/LoanApplication.java"].encode())
    entity = next(n for n in parsed.nodes if n.kind == "class").attrs["entity"]
    assert entity == {"name": "LoanApplication", "table": "LOAN_APPLICATION", "tables": ["LOAN_APPLICANT"]}
    assert snake_table("LoanApplication") == "LOAN_APPLICATION" and snake_table("HTTPLog") == "HTTP_LOG"


def test_the_monoliths_sql_is_read_as_before(tmp_path):
    """No entity in the monolith: its iBatis and inline SQL keep their table names (the resolver only maps JPA's)."""
    from test_lifecycle import _repos

    _repos(tmp_path)
    with session() as s:
        tables = {n.fqn for n in s.execute(select(Node).where(Node.kind == "table")).scalars()}
    assert "LOAN" in tables
