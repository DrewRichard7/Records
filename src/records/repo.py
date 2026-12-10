from datetime import datetime
from urllib.parse import urlsplit

from sqlalchemy import case, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import contains_eager, joinedload, selectinload
from sqlmodel import Session, col, select

from records.models import AppSetting, Category, Entry, utc_now

SORT_COLUMNS = {
        "Title": Entry.title,
        "Creator": Entry.creator,
        "Created": Entry.created_at,
        }


class DuplicateCategoryError(ValueError):
    """Raised when a category name violates the unique constraint."""


def is_safe_http_url(value: str) -> bool:
    cleaned = value.strip()
    if not cleaned or any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        return False
    try:
        parsed = urlsplit(cleaned)
    except ValueError:
        return False
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def normalize_http_url(value: str, field_name: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        return ""
    if not is_safe_http_url(cleaned):
        raise ValueError(f"{field_name} must be an http:// or https:// URL")
    return cleaned


def get_setting(session: Session, key: str) -> str:
    setting = session.get(AppSetting, key)
    return setting.value if setting else ""


def set_setting(session: Session, key: str, value: str) -> AppSetting:
    setting = session.get(AppSetting, key)
    if setting is None:
        setting = AppSetting(key=key, value=value.strip(), updated_at=utc_now())
    else:
        setting.value = value.strip()
        setting.updated_at = utc_now()
    session.add(setting)
    session.commit()
    session.refresh(setting)
    return setting

def create_category(session: Session, name: str, description: str = "") -> Category:
    """Create a new category from variables defined in models.py and set in db.py"""
    cleaned_name = name.strip()
    if not cleaned_name:
        raise ValueError("Category name is required")
    now = utc_now()
    category = Category(name=cleaned_name, description=description.strip(), created_at=now, updated_at=now)
    session.add(category)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise DuplicateCategoryError("A category with that name already exists.") from exc
    session.refresh(category)
    return category

def list_categories(session: Session) -> list[Category]:
    """Lists the categories that have been created."""
    statement = select(Category).order_by(Category.name)
    return list(session.exec(statement))


def list_categories_with_counts(session: Session, *, search: str = "", sort_by: str = "created") -> list[tuple[Category, int]]:
    statement = (
        select(Category, func.count(Entry.id))
        .outerjoin(Entry)
        .group_by(Category.id)
    )
    term = search.strip()
    if term:
        pattern = f"%{term}%"
        statement = statement.where(or_(col(Category.name).ilike(pattern), col(Category.description).ilike(pattern)))
    if sort_by == "name":
        statement = statement.order_by(Category.name)
    else:
        statement = statement.order_by(Category.created_at.desc(), Category.name)
    return [(category, count) for category, count in session.exec(statement).all()]


def count_entries(session: Session) -> int:
    return session.exec(select(func.count(Entry.id))).one()


def count_categories(session: Session) -> int:
    return session.exec(select(func.count(Category.id))).one()


def count_entries_with_documents(session: Session) -> int:
    statement = select(func.count(Entry.id)).where(Entry.document_filename != "")
    return session.exec(statement).one()


def get_category(session: Session, category_id: int) -> Category | None:
    return session.get(Category, category_id)


def update_category(session: Session, category_id: int, *, name: str, description: str = "") -> Category | None:
    cleaned_name = name.strip()
    if not cleaned_name:
        raise ValueError("Category name is required")
    category = session.get(Category, category_id)
    if category is None:
        return None
    category.name = cleaned_name
    category.description = description.strip()
    category.updated_at = utc_now()
    session.add(category)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise DuplicateCategoryError("A category with that name already exists.") from exc
    session.refresh(category)
    return category


def delete_category(session: Session, category_id: int) -> bool:
    category = session.get(Category, category_id)
    if category is None:
        return False
    for entry in list(category.entries):
        session.delete(entry)
    session.delete(category)
    session.commit()
    return True


def create_entry(
        session: Session,
        *,
        category_id: int,
        title: str,
        creator: str,
        tags: str = "",
        notes: str = "",
        source_url: str = "",
        image_url: str = "",
        document_filename: str = "",
        document_original_name: str = "",
        document_content_type: str = "",
        ) -> Entry:
    """
    takes in variables from the Entry model defined in models.py and set in db.py and adds them to the records.db
    """
    cleaned_title = title.strip()
    if not cleaned_title:
        raise ValueError("Entry title is required")
    if session.get(Category, category_id) is None:
        raise ValueError("Category does not exist")
    normalized_source_url = normalize_http_url(source_url, "Source URL")
    normalized_image_url = normalize_http_url(image_url, "Image URL")
    now = utc_now()
    entry = Entry(
            category_id=category_id,
            title=cleaned_title,
            creator=creator.strip(),
            tags=tags.strip(),
            notes=notes.strip(),
            source_url=normalized_source_url,
            image_url=normalized_image_url,
            document_filename=document_filename.strip(),
            document_original_name=document_original_name.strip(),
            document_content_type=document_content_type.strip(),
            created_at=now,
            updated_at=now,
            )
    session.add(entry)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise ValueError("Category does not exist") from exc
    session.refresh(entry)
    return entry


def list_entries(
        session: Session,
        *,
        category_id: int | None = None,
        search: str = "",
        creator: str = "",
        tag: str = "",
        sort_by: str = "Title",
        limit: int | None = None,
        ) -> list[Entry]:
    statement = select(Entry).join(Category).options(contains_eager(Entry.category))

    if category_id is not None:
        statement = statement.where(Entry.category_id == category_id)

    creator_term = creator.strip()
    if creator_term:
        statement = statement.where(col(Entry.creator).ilike(f"%{creator_term}%"))

    tag_term = tag.strip()
    if tag_term:
        statement = statement.where(Entry.tags != "")

    term = search.strip()
    if term:
        pattern = f"%{term}%"
        starts_pattern = f"{term}%"
        statement = statement.where(
                or_(
                    col(Entry.title).ilike(pattern),
                    col(Entry.creator).ilike(pattern),
                    col(Entry.tags).ilike(pattern),
                    col(Entry.notes).ilike(pattern),
                    col(Entry.source_url).ilike(pattern),
                    col(Entry.document_original_name).ilike(pattern),
                    col(Category.name).ilike(pattern),
                    )
                )

        title_lower = func.lower(Entry.title)
        term_lower = term.lower()
        rank = case(
            (title_lower == term_lower, 0),
            (col(Entry.title).ilike(starts_pattern), 1),
            (col(Category.name).ilike(pattern), 2),
            (col(Entry.tags).ilike(pattern), 3),
            (col(Entry.creator).ilike(pattern), 4),
            (col(Entry.title).ilike(pattern), 5),
            (col(Entry.document_original_name).ilike(pattern), 6),
            (col(Entry.source_url).ilike(pattern), 7),
            (col(Entry.notes).ilike(pattern), 8),
            else_=9,
        )
        statement = statement.order_by(rank, Entry.title, Entry.updated_at.desc())
    else:
        sort_column = SORT_COLUMNS.get(sort_by, Entry.title)
        if sort_by == "Created":
            statement = statement.order_by(sort_column.desc())
        else:
            statement = statement.order_by(sort_column, Entry.title)

    if limit is not None and not tag_term:
        statement = statement.limit(limit)

    entries = list(session.exec(statement))
    if tag_term:
        wanted_tag = tag_term.lower()
        entries = [entry for entry in entries if any(item.lower() == wanted_tag for item in split_tags(entry.tags))]
        if limit is not None:
            entries = entries[:limit]
    return entries


def update_entry(
        session: Session,
        entry_id: int,
        *,
        category_id: int,
        title: str,
        creator: str,
        tags: str = "",
        notes: str = "",
        source_url: str = "",
        image_url: str = "",
        document_filename: str | None = None,
        document_original_name: str | None = None,
        document_content_type: str | None = None,
        ) -> Entry | None:
    cleaned_title = title.strip()
    if not cleaned_title:
        raise ValueError("Entry title is required")
    entry = session.get(Entry, entry_id)
    if entry is None:
        return None
    if session.get(Category, category_id) is None:
        raise ValueError("Category does not exist")

    normalized_source_url = normalize_http_url(source_url, "Source URL")
    normalized_image_url = normalize_http_url(image_url, "Image URL")

    entry.category_id = category_id
    entry.title = cleaned_title
    entry.creator = creator.strip()
    entry.tags = tags.strip()
    entry.notes = notes.strip()
    entry.source_url = normalized_source_url
    entry.image_url = normalized_image_url
    if document_filename is not None:
        entry.document_filename = document_filename.strip()
    if document_original_name is not None:
        entry.document_original_name = document_original_name.strip()
    if document_content_type is not None:
        entry.document_content_type = document_content_type.strip()
    entry.updated_at = utc_now()

    session.add(entry)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise ValueError("Category does not exist") from exc
    session.refresh(entry)
    return entry


def get_entry(session: Session, entry_id: int) -> Entry | None:
    return session.get(Entry, entry_id)


def delete_entry(session: Session, entry_id: int) -> bool:
    entry = session.get(Entry, entry_id)
    if entry is None:
        return False
    session.delete(entry)
    session.commit()
    return True


def recent_entries(session: Session, limit: int = 8) -> list[Entry]:
    statement = (
        select(Entry)
        .order_by(Entry.created_at.desc(), Entry.id.desc())
        .limit(limit)
        .options(selectinload(Entry.category))
    )
    return list(session.exec(statement))


def random_entry(
    session: Session, *, category_id: int | None = None, exclude_id: int | None = None
) -> Entry | None:
    statement = select(Entry).options(joinedload(Entry.category))
    if category_id is not None:
        statement = statement.where(Entry.category_id == category_id)
    if exclude_id is not None:
        statement = statement.where(Entry.id != exclude_id)
    return session.exec(statement.order_by(func.random()).limit(1)).one_or_none()


def recent_cover_urls_by_category(session: Session, *, per_category: int = 3) -> dict[int, list[str]]:
    ranked = (
        select(
            Entry.category_id,
            Entry.image_url,
            func.row_number()
            .over(
                partition_by=Entry.category_id,
                order_by=(Entry.created_at.desc(), Entry.id.desc()),
            )
            .label("rn"),
        )
        .where(
            or_(
                col(Entry.image_url).ilike("http://%"),
                col(Entry.image_url).ilike("https://%"),
            )
        )
        .subquery()
    )
    statement = (
        select(ranked.c.category_id, ranked.c.image_url)
        .where(ranked.c.rn <= per_category + 2)
        .order_by(ranked.c.category_id, ranked.c.rn)
    )
    covers: dict[int, list[str]] = {}
    for category_id, url in session.exec(statement):
        if len(covers.get(category_id, ())) < per_category and is_safe_http_url(url):
            covers.setdefault(category_id, []).append(url)
    return covers


def list_shelf_spines(
    session: Session, *, category_id: int, offset: int = 0, limit: int = 100
) -> tuple[list[Entry], bool]:
    statement = (
        select(Entry)
        .where(Entry.category_id == category_id)
        .options(joinedload(Entry.category))
        .order_by(func.lower(Entry.title), Entry.id)
        .offset(offset)
        .limit(limit + 1)
    )
    rows = list(session.exec(statement))
    has_more = len(rows) > limit
    return rows[:limit], has_more


def get_shelf_entry(session: Session, entry_id: int, *, category_id: int | None = None) -> Entry | None:
    statement = select(Entry).where(Entry.id == entry_id).options(joinedload(Entry.category))
    if category_id is not None:
        statement = statement.where(Entry.category_id == category_id)
    return session.exec(statement).one_or_none()


def count_distinct_creators(session: Session) -> int:
    statement = select(func.count(func.distinct(Entry.creator))).where(Entry.creator != "")
    return session.exec(statement).one()


def distinct_creators(session: Session, category_id: int | None = None) -> list[str]:
    statement = select(Entry.creator).where(Entry.creator != "")
    if category_id is not None:
        statement = statement.where(Entry.category_id == category_id)
    statement = statement.distinct().order_by(Entry.creator)
    return list(session.exec(statement))


def split_tags(tags: str) -> list[str]:
    return [tag.strip() for tag in tags.split(",") if tag.strip()]


def distinct_tags(session: Session, category_id: int | None = None) -> list[str]:
    statement = select(Entry.tags).where(Entry.tags != "")
    if category_id is not None:
        statement = statement.where(Entry.category_id == category_id)
    tags: set[str] = set()
    for value in session.exec(statement):
        tags.update(split_tags(value))
    return sorted(tags, key=str.lower)


def top_categories(session: Session, limit: int = 8) -> list[tuple[Category, int]]:
    statement = (
        select(Category, func.count(Entry.id).label("entry_count"))
        .outerjoin(Entry)
        .group_by(Category.id)
        .order_by(func.count(Entry.id).desc(), Category.name)
        .limit(limit)
    )
    return [(category, count) for category, count in session.exec(statement).all()]


def top_creators(session: Session, limit: int = 8) -> list[tuple[str, int]]:
    statement = (
        select(Entry.creator, func.count(Entry.id).label("entry_count"))
        .where(Entry.creator != "")
        .group_by(Entry.creator)
        .order_by(func.count(Entry.id).desc(), Entry.creator)
        .limit(limit)
    )
    return [(creator, count) for creator, count in session.exec(statement).all()]


def tag_counts(session: Session, limit: int | None = None) -> list[tuple[str, int]]:
    counts: dict[str, tuple[str, int]] = {}
    for value in session.exec(select(Entry.tags).where(Entry.tags != "")):
        for tag in split_tags(value):
            key = tag.lower()
            label, count = counts.get(key, (tag, 0))
            counts[key] = (label, count + 1)
    ranked = sorted(counts.values(), key=lambda item: (-item[1], item[0].lower()))
    return ranked[:limit] if limit else ranked


def collection_stats(
    session: Session,
    *,
    ranked_tag_counts: list[tuple[str, int]] | None = None,
) -> dict[str, int | str]:
    entry_count = count_entries(session)
    category_count = count_categories(session)
    tag_list = tag_counts(session) if ranked_tag_counts is None else ranked_tag_counts
    creator_count = count_distinct_creators(session)
    file_count = count_entries_with_documents(session)
    top_tag = tag_list[0][0] if tag_list else ""
    return {
        "category_count": category_count,
        "entry_count": entry_count,
        "tag_count": len(tag_list),
        "creator_count": creator_count,
        "file_count": file_count,
        "top_tag": top_tag,
    }


def format_datetime(value: datetime) -> str:
    return value.strftime("%Y-%m-%d")
