# Academic Resource System

This project is a Django-based web application for managing and booking academic resources. It provides a platform for users to browse and book available resources, and for administrators to manage resources, users, and bookings.

## Project Structure

The project is organized as follows:

- `config/`: Contains the main Django project configuration, including `settings.py`, `urls.py`, and `wsgi.py`.
- `booking/`: A Django app to manage resources and bookings.
- `core/`: A Django app for core functionalities like user management, profiles, and authentication.
- `templates/`: Contains all the HTML templates for the project.
- `static/`: Contains static files like CSS, JavaScript, and images.
- `media/`: This directory will store user-uploaded files, such as images for the resources.
- `requirements.txt`: A list of all Python dependencies for the project.
- `manage.py`: The command-line utility for Django project management.

## Getting Started

Follow these instructions to get a copy of the project up and running on your local machine for development and testing purposes.

### Prerequisites

- Python 3.10 or higher
- pip (Python package installer)
- Git

### Installation

1.  **Clone the repository** (if you have it on a git server):

    ```bash
    git clone <your-repository-url>
    cd AcademicResourceSystem
    ```

2.  **Create and activate a virtual environment:**

    On Windows:
    ```bash
    python -m venv venv
    venv\Scripts\activate
    ```

    On macOS and Linux:
    ```bash
    python3 -m venv venv
    source venv/bin/activate
    ```

3.  **Install the dependencies:**

    ```bash
    pip install -r requirements.txt
    ```

4.  **Apply database migrations:**

    ```bash
    python manage.py migrate
    ```

5.  **Create a superuser** (to access the admin panel):

    ```bash
    python manage.py createsuperuser
    ```

6.  **Run the development server:**

    ```bash
    python manage.py runserver
    ```

The application will be available at `http://127.0.0.1:8000`.

## Features

- User registration and authentication
- Resource browsing and booking
- User booking history
- Admin panel for managing users, resources, and bookings
- Notifications for booking status updates
- User blocking and management
- Recurring bookings (daily/weekly) with series pause/resume/cancel controls
- Booking reschedule/edit flow for active requests
- Waitlist support with priority-based promotion
- Priority-based approval conflict handling (role + purpose scoring)
- Booking quotas (user/department daily and weekly limits)
- Resource maintenance/blackout windows
- QR-based check-in/check-out for approved bookings
- Automatic check-in reminder mail 10 minutes before slot start
- Automatic no-show marking after grace window
- Booking policy management (quotas, check-in/no-show grace, auto-approval threshold)
- Reports dashboard with demand forecast and no-show metrics
- Booking export (CSV and ICS)
- Notification preferences (in-app/email per event category)
- Audit logs for key administrative actions
- Token-authenticated API endpoints plus public API docs page

## Automation Runner

To run booking automations (check-in reminders, ending-slot reminders, no-show marking, auto check-out, and waitlist promotion) without opening admin pages, use:

```bash
python manage.py run_booking_automation
```

For continuous local execution:

```bash
python manage.py run_booking_automation --loop --interval 60
```

In production, schedule `python manage.py run_booking_automation` every minute via cron/Task Scheduler.
