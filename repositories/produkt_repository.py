from sqlalchemy import Select, distinct, func, select
from sqlalchemy.orm import Session

from db.models import Hurtownia, Nazwy_produktow, Produkt
from domain.product_validator import ProductValidator
from domain.scraped_product import ScrapedProduct
from repositories.base_repository import BaseRepository


class ProduktRepository(BaseRepository):
    def __init__(self, session: Session, validator: ProductValidator | None = None) -> None:
        super().__init__(session)
        self._validator = validator or ProductValidator()

    def save(self, hurtownia_id: int, data: ScrapedProduct) -> str:
        """Zwraca \"inserted\" albo \"updated\"."""
        kod = self._validator.validate(data)

        stmt = select(Produkt).where(
            Produkt.hurtownia_id == hurtownia_id, Produkt.kod == kod
        )
        # one_or_none: duplikaty pary (hurtownia, kod) zgłoszą błąd zamiast cichej aktualizacji.
        produkt = self._session.scalars(stmt).one_or_none()

        if produkt is None:
            self._session.add(Produkt(
                hurtownia_id=hurtownia_id,
                kod=kod,
                netto=data.cena_netto,
                brutto=data.cena_brutto,
                jednostka=data.jednostka,
            ))
            return "inserted"

        produkt.netto = data.cena_netto
        produkt.brutto = data.cena_brutto
        produkt.jednostka = data.jednostka
        return "updated"

    @staticmethod
    def _oferty_statement() -> Select:
        return (
            select(
                Hurtownia.nazwa.label("hurtownia"),
                Produkt.netto.label("cena_netto"),
                Produkt.brutto.label("cena_brutto"),
                Produkt.jednostka.label("jednostka"),
            )
            .select_from(Produkt)
            .join(Hurtownia, Produkt.hurtownia_id == Hurtownia.hurtownia_id)
        )

    def get_oferty(self, *, hurtownia_id: int | None = None,
                   kod: str | None = None) -> list[dict]:
        stmt = self._oferty_statement()
        if hurtownia_id is not None:
            stmt = stmt.where(Produkt.hurtownia_id == hurtownia_id)
        if kod is not None:
            stmt = stmt.where(Produkt.kod == kod)
        stmt = stmt.order_by(Produkt.produkt_id)
        return [dict(row) for row in self._session.execute(stmt).mappings().all()]

    def get_oferta_by_hurtownia_nazwa(self, hurtownia_nazwa: str, kod: str) -> dict | None:
        """Cena produktu w hurtowni wskazanej nazwą (bez względu na wielkość liter)."""
        stmt = (
            self._oferty_statement()
            .where(
                func.lower(Hurtownia.nazwa) == hurtownia_nazwa.strip().lower(),
                Produkt.kod == kod.strip(),
            )
            .order_by(Produkt.produkt_id)
            .limit(1)
        )
        row = self._session.execute(stmt).mappings().first()
        return dict(row) if row is not None else None

    @staticmethod
    def _filtruj_nazwy(stmt: Select, kod: str | None, q: str | None,
                       tryb: str = "nazwa") -> Select:
        """Filtr po kodzie i wyszukiwanie.

        tryb "nazwa": każde słowo z q musi wystąpić w nazwie (AND, bez wielkości liter).
        tryb "kod": q (same cyfry) musi być fragmentem kodu.
        """
        if kod is not None:
            stmt = stmt.where(Nazwy_produktow.kod == kod)
        if tryb == "kod":
            # q to wyłącznie cyfry ASCII, więc nie trzeba escapować znaków LIKE.
            return stmt.where(Nazwy_produktow.kod.like(f"%{(q or '').strip()}%"))
        for slowo in (q or "").split():
            # Znaki specjalne LIKE traktujemy dosłownie.
            escaped = (slowo.replace("\\", "\\\\")
                       .replace("%", "\\%")
                       .replace("_", "\\_"))
            stmt = stmt.where(Nazwy_produktow.nazwa.ilike(f"%{escaped}%", escape="\\"))
        return stmt

    def _tryb_wyszukiwania(self, q: str | None) -> str:
        """"kod" tylko gdy q to same cyfry i żaden produkt nie ma q w nazwie; inaczej "nazwa"."""
        fraza = (q or "").strip()
        if not (fraza and fraza.isascii() and fraza.isdigit()):
            return "nazwa"
        probe = self._filtruj_nazwy(select(Nazwy_produktow.kod), None, fraza, "nazwa").limit(1)
        if self._session.execute(probe).first() is None:
            return "kod"
        return "nazwa"

    def get_nazwy(self, *, kod: str | None = None, q: str | None = None,
                  limit: int = 100, offset: int = 0,
                  sort: str = "kod") -> list[dict]:
        """sort: kod | nazwa_asc | nazwa_desc | cena_asc | cena_desc.

        Cena = najniższa cena brutto spośród hurtowni; produkty bez ofert trafiają na koniec.
        Kod jest kluczem pomocniczym, więc kolejność (i paginacja) jest deterministyczna.
        """
        stmt = select(
            Nazwy_produktow.kod.label("kod"),
            Nazwy_produktow.nazwa.label("nazwa"),
        )

        if sort in ("cena_asc", "cena_desc"):
            ceny = (
                select(
                    Produkt.kod.label("kod"),
                    func.min(Produkt.brutto).label("min_cena"),
                )
                .group_by(Produkt.kod)
                .subquery()
            )
            stmt = stmt.outerjoin(ceny, ceny.c.kod == Nazwy_produktow.kod)
            cena = ceny.c.min_cena.asc() if sort == "cena_asc" else ceny.c.min_cena.desc()
            order = (ceny.c.min_cena.is_(None), cena, Nazwy_produktow.kod)
        elif sort == "nazwa_asc":
            order = (Nazwy_produktow.nazwa.asc(), Nazwy_produktow.kod)
        elif sort == "nazwa_desc":
            order = (Nazwy_produktow.nazwa.desc(), Nazwy_produktow.kod)
        else:
            order = (Nazwy_produktow.kod,)

        stmt = self._filtruj_nazwy(stmt, kod, q, self._tryb_wyszukiwania(q))
        stmt = stmt.order_by(*order).offset(offset).limit(limit)
        return [dict(row) for row in self._session.execute(stmt).mappings().all()]

    def count_nazwy(self, *, q: str | None = None) -> int:
        stmt = select(func.count(distinct(Nazwy_produktow.kod)))
        stmt = self._filtruj_nazwy(stmt, None, q, self._tryb_wyszukiwania(q))
        return self._session.execute(stmt).scalar_one()
