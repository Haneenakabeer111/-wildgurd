from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static
from django.contrib.auth import views as auth_views
from offices import views as office_views
from . import views

# ====================================================
# ADMIN SITE CUSTOMIZATION (Government Style)
# ====================================================

admin.site.site_header = "Forest Wildlife Surveillance System"
admin.site.site_title = "Forest Control Panel"
admin.site.index_title = "Government Monitoring Dashboard"

# ====================================================
# MAIN URL PATTERNS
# ====================================================

urlpatterns = [

    # ====================================================
    # ADMIN PANEL
    # ====================================================
    path('admin/', admin.site.urls),

    # ====================================================
    # AUTHENTICATION
    # ====================================================
    path('', views.login_view, name='login'),
    path('register/', views.register_view, name='register'),
    path('logout/', views.logout_view, name='logout'),

    # Password Management (Custom Templates Recommended)
    path('password_change/',
         auth_views.PasswordChangeView.as_view(
             template_name='auth/password_change.html'
         ),
         name='password_change'),

    path('password_change/done/',
         auth_views.PasswordChangeDoneView.as_view(
             template_name='auth/password_change_done.html'
         ),
         name='password_change_done'),

    path('password_reset/',
         auth_views.PasswordResetView.as_view(
             template_name='auth/password_reset.html'
         ),
         name='password_reset'),

    path('password_reset/done/',
         auth_views.PasswordResetDoneView.as_view(
             template_name='auth/password_reset_done.html'
         ),
         name='password_reset_done'),

    path('reset/<uidb64>/<token>/',
         auth_views.PasswordResetConfirmView.as_view(
             template_name='auth/password_reset_confirm.html'
         ),
         name='password_reset_confirm'),

    path('reset/done/',
         auth_views.PasswordResetCompleteView.as_view(
             template_name='auth/password_reset_complete.html'
         ),
         name='password_reset_complete'),

    # ====================================================
    # DASHBOARDS
    # ====================================================
    path('dashboard/admin/', views.admin_dashboard, name='admin_dashboard'),
    path('dashboard/admin/section/', views.admin_section, name='admin_section'),
    path('dashboard/officer/', views.officer_dashboard, name='officer_dashboard'),
    path('dashboard/officer/section/', views.officer_section, name='officer_section'),
    path('dashboard/office/', views.office_dashboard, name='office_dashboard'),
    path('dashboard/office/section/', views.office_section, name='office_section'),
    path('dashboard/farmer/', views.farmer_dashboard, name='farmer_dashboard'),
    path('dashboard/farmer/section/', views.farmer_section, name='farmer_section'),
    path('dashboard/resident/', views.user_dashboard, name='user_dashboard'),
    path('dashboard/resident/section/', views.resident_section, name='resident_section'),

    # ====================================================
    # PROFILE
    # ====================================================
    path('profile/', views.profile_view, name='profile'),
    path('profile/officer/', views.officer_profile, name='officer_profile'),
    path('profile/officer/<int:user_id>/', views.view_officer_profile, name='view_officer_profile'),

    # ====================================================
    # MANAGEMENT (ADMIN)
    # ====================================================
    path('add-animal/', views.add_animal_view, name='add_animal'),
    path('animals/', views.view_animals, name='view_animals'),
    path('stations/', views.view_stations, name='view_stations'),
    path('stations/districts/add/', views.add_district, name='add_district'),
    path('stations/divisions/add/', views.add_division, name='add_division'),
    path('stations/add/', views.add_station, name='add_station'),
    path('stations/<int:station_id>/edit/', views.edit_station, name='edit_station'),
    path('stations/<int:station_id>/delete/', views.delete_station, name='delete_station'),
    path('add-officer/', views.add_officer, name='add_officer'),
    path('officers/<int:officer_id>/edit/', views.edit_officer, name='edit_officer'),
    path('api/offices/<int:office_id>/stations/', views.get_stations_for_office, name='get_stations_for_office'),
    path('add-office/', office_views.create_office, name='add_office'),
    path('delete-office/<int:pk>/', office_views.delete_office, name='delete_office'),
    path('offices/', include('offices.urls', namespace='offices')),


    # ====================================================
    # COMPLAINTS
    # ====================================================
    path('complaints/add/', views.add_complaint_view, name='add_complaint'),
    path('complaints/', views.view_complaints, name='view_complaints'),
    path('complaints/list/', views.view_complaints, name='complaint_list'),
    path('complaints/<int:complaint_id>/resolve/',
         views.resolve_complaint,
         name='resolve_complaint'),
    path('complaints/<int:complaint_id>/mark-resolved/',
         views.resolve_complaint,
         name='mark_resolved'),
    path('complaints/<int:complaint_id>/assign/',
         views.assign_officer,
         name='assign_officer'),
    path('complaints/<int:complaint_id>/alert/',
         views.send_alert_complaint,
         name='send_alert_complaint'),
    path('complaints/<int:complaint_id>/delete/',
         views.delete_complaint,
         name='delete_complaint'),

    # ====================================================
    # AI DETECTION
    # ====================================================
    path('detect/', views.detect_animal_view, name='detect_animal'),
    path('detect/process/', views.process_image_view, name='process_image_upload'),
    path('process_image/', views.process_image, name='process_image'),
    path('detections/', views.view_detections, name='view_detections'),
    path('detections/<int:event_id>/action/',
         views.mark_action_taken,
         name='mark_action_taken'),

    # ====================================================
    # USERS & OFFICERS
    # ====================================================
    path('users/', views.view_users, name='users_list'),
    path('users/<int:user_id>/delete/', views.delete_user, name='delete_user'),
    path('officers/', views.view_officers, name='view_officers'),
    path('farmers/', views.view_farmers, name='view_farmers'),
    path('residents/', views.view_residents, name='view_residents'),

    # ====================================================
    # DEVICES & LOCATIONS
    # ====================================================
    path('cameras/', views.view_cameras, name='view_cameras'),
    path('cameras/add/', views.add_camera, name='add_camera'),
    path('cameras/<int:camera_id>/live/', views.camera_live, name='camera_live'),
    path('cameras/<int:camera_id>/alert/', views.send_alert, name='send_alert'),
    path('cameras/<int:camera_id>/edit/', views.edit_camera, name='edit_camera'),
    path('cameras/<int:camera_id>/delete/', views.delete_camera, name='delete_camera'),
    path('cameras/test-feed/', views.test_camera_feed, name='test_camera_feed'),

    # ====================================================
    # OFFICER ACTION PANEL
    # ====================================================
    path('video/', views.video_feed, name='video_feed'),
    path('video/<str:camera_id>/', views.video_feed, name='video_feed_camera'),

    path('detection/start/', views.start_detection, name='start_detection'),
    path('detection/stop/', views.stop_detection, name='stop_detection'),

    path('alert/farmers/', views.alert_farmers, name='alert_farmers'),
    path('alert/residents/', views.alert_residents, name='alert_residents'),
    path('rescue/call/', views.call_rescue, name='call_rescue'),

    # ====================================================
    # LIVE SYSTEM (REAL-TIME COMMAND CENTER)
    # ====================================================
    path('alerts/live/', views.alerts_live, name='alerts_live'),
    path('analytics/', views.analytics_dashboard, name='analytics_dashboard'),
    # ====================================================
    # API (VERSIONED - FUTURE READY)
    # ====================================================
    path('api/v1/dashboard-stats/', views.get_dashboard_stats, name='api_dashboard_stats'),
    path('api/live-alerts/', views.get_live_alerts, name='get_live_alerts'),

    # ====================================================
    # ADVANCED FEATURES (NEW)
    # ====================================================
    
    # 1. Tracking
    path('tracking/', views.tracking_dashboard, name='tracking_dashboard'),
    path('api/tracks/', views.get_animal_tracks, name='api_get_tracks'),

    # 2. Heatmap
    path('analytics/heatmap/', views.heatmap_dashboard, name='heatmap_dashboard'),
    path('api/heatmap-data/', views.get_heatmap_data, name='api_heatmap_data'),

    # 3. Seasonal Prediction
    path('analytics/seasonal/', views.seasonal_prediction, name='seasonal_prediction'),

    # 4. Live GPS
    path('api/location/update/', views.update_live_location, name='update_live_location'),
    path('api/location/users/', views.get_user_locations, name='get_user_locations'),

]

# ====================================================
# MEDIA SERVING (DEV ONLY)
# ====================================================
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
