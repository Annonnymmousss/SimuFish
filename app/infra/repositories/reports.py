"""Insert-only report snapshots scoped to the primary run."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.reports import AnalystReport
from app.infra.models import AnalysisReportRow


class ReportRepository:
    def __init__(self, session: AsyncSession, run_id: UUID) -> None:
        self.session, self.run_id = session, run_id

    async def add(self, draft: AnalystReport, result: AnalystReport) -> None:
        if result.id is None or draft.run_ids[0] != self.run_id or result.run_ids[0] != self.run_id:
            raise ValueError("stored report requires its own primary run and ID")
        submitted = {
            (section.name, index): claim
            for section in draft.sections
            for index, claim in enumerate(section.claims)
        }
        reviewed = {(review.section, review.index): review.original for review in result.reviews}
        if submitted != reviewed:
            raise ValueError("stored audit must account for every original submitted claim")
        self.session.add(
            AnalysisReportRow(
                id=result.id,
                run_id=self.run_id,
                draft=draft.model_dump(mode="json"),
                result=result.model_dump(mode="json"),
                groundedness_score=result.groundedness_score,
            )
        )
        await self.session.flush()

    async def get(self, report_id: UUID) -> AnalystReport | None:
        row = await self.session.scalar(
            select(AnalysisReportRow).where(
                AnalysisReportRow.id == report_id, AnalysisReportRow.run_id == self.run_id
            )
        )
        return AnalystReport.model_validate(row.result) if row is not None else None
