from fastapi import APIRouter

from app.api.routes import (
    activity, approvals, clarifications, daily, dashboard, documents, health, imports, jobs, projects, search, settings, simulation,
    sources, specialists,
)

api_router = APIRouter(prefix="/api")
api_router.include_router(health.router)
api_router.include_router(projects.router)
api_router.include_router(dashboard.router)
api_router.include_router(jobs.router)
api_router.include_router(specialists.router)
api_router.include_router(approvals.router)
api_router.include_router(clarifications.router)
api_router.include_router(activity.router)
api_router.include_router(simulation.router)
api_router.include_router(documents.router)
api_router.include_router(search.router)
api_router.include_router(settings.router)
api_router.include_router(imports.router)
api_router.include_router(daily.router)
api_router.include_router(sources.router)
