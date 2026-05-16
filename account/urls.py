from django.urls import path
from . import views

urlpatterns=[
    path('', views.login_page, name='home'),
    path('dashboard/', views.dashboard, name='dashboard'),  
    path('projection/tasks/', views.tasks_by_domain, name='projection_tasks'),
    path('projection/subtasks/', views.subtasks_by_task, name='projection_subtasks'),
    path('logout/', views.custom_logout, name='logout'),
]
