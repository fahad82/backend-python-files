from flask import request, jsonify
from psycopg2.extras import RealDictCursor
import psycopg2
from datetime import datetime, timedelta

def register_dashboard_routes(app, get_db):
    """
    Register dashboard routes with the Flask app focused on log_time analytics with status
    """
    
    # ==================== STATUS-BASED APIS ====================
    
    # Status-based trip counts for each section
    @app.route('/api/dashboard/status-counts', methods=['GET'])
    def get_status_counts():
        """
        Get trip counts for each status (planned, started, approved, completed)
        """
        conn = None
        try:
            conn = get_db()
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("""
                    SELECT 
                        status,
                        COUNT(*) as count
                    FROM public.trip_logs 
                    GROUP BY status
                """)
                status_counts = cur.fetchall()
                
                counts_dict = {item['status']: item['count'] for item in status_counts}
                all_statuses = ['planned', 'started', 'approved', 'completed']
                result = {status: counts_dict.get(status, 0) for status in all_statuses}
                
                return jsonify(result), 200
                
        except psycopg2.OperationalError as e:
            return jsonify({"error": f"Database connection failed: {str(e)}"}), 500
        except Exception as ex:
            return jsonify({"error": f"Database error: {str(ex)}"}), 500
        finally:
            if conn:
                conn.close()

    # Status-based trip counts by time periods
    @app.route('/api/dashboard/status-trip-counts', methods=['GET'])
    def get_status_trip_counts():
        """
        Get trip counts for each status across different time periods
        """
        conn = None
        try:
            conn = get_db()
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                # Last month counts by status
                cur.execute("""
                    SELECT status, COUNT(*) as count
                    FROM public.trip_logs 
                    WHERE log_time >= DATE_TRUNC('month', CURRENT_DATE - INTERVAL '1 month')
                    AND log_time < DATE_TRUNC('month', CURRENT_DATE)
                    GROUP BY status
                """)
                last_month_data = cur.fetchall()
                last_month = {item['status']: item['count'] for item in last_month_data}
                
                # Last 6 months counts by status
                cur.execute("""
                    SELECT status, COUNT(*) as count
                    FROM public.trip_logs 
                    WHERE log_time >= CURRENT_DATE - INTERVAL '6 months'
                    GROUP BY status
                """)
                last_6_months_data = cur.fetchall()
                last_6_months = {item['status']: item['count'] for item in last_6_months_data}
                
                # Last year counts by status
                cur.execute("""
                    SELECT status, COUNT(*) as count
                    FROM public.trip_logs 
                    WHERE log_time >= CURRENT_DATE - INTERVAL '1 year'
                    GROUP BY status
                """)
                last_year_data = cur.fetchall()
                last_year = {item['status']: item['count'] for item in last_year_data}
                
                all_statuses = ['planned', 'started', 'approved', 'completed']
                
                result = {
                    'last_month': {status: last_month.get(status, 0) for status in all_statuses},
                    'last_6_months': {status: last_6_months.get(status, 0) for status in all_statuses},
                    'last_year': {status: last_year.get(status, 0) for status in all_statuses}
                }
                
                return jsonify(result), 200
                
        except psycopg2.OperationalError as e:
            return jsonify({"error": f"Database connection failed: {str(e)}"}), 500
        except Exception as ex:
            return jsonify({"error": f"Database error: {str(ex)}"}), 500
        finally:
            if conn:
                conn.close()

    # Planned trips with details
    @app.route('/api/dashboard/trips/planned', methods=['GET'])
    def get_planned_trips():
        return get_trips_by_status('planned')

    # Started trips with details
    @app.route('/api/dashboard/trips/started', methods=['GET'])
    def get_started_trips():
        return get_trips_by_status('started')

    # Approved trips with details
    @app.route('/api/dashboard/trips/approved', methods=['GET'])
    def get_approved_trips():
        return get_trips_by_status('approved')

    # Completed trips with details
    @app.route('/api/dashboard/trips/completed', methods=['GET'])
    def get_completed_trips():
        return get_trips_by_status('completed')

    # Helper function to get trips by status
    def get_trips_by_status(status):
        page = request.args.get('page', 1, type=int)
        per_page = request.args.get('per_page', 10, type=int)
        offset = (page - 1) * per_page
        
        conn = None
        try:
            conn = get_db()
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                # Get total count with DISTINCT
                cur.execute("""
                    SELECT COUNT(DISTINCT tl.trip_id) as total_count 
                    FROM public.trip_logs tl
                    JOIN public.add_trip_col atc ON tl.trip_id = atc.trip_log_id
                    JOIN public.vehicles v ON tl.vehicle_id = v.id
                    JOIN public.carriers c ON atc.carrier_id = c.id
                    JOIN public.routes r ON tl.route_id = r.id
                    WHERE tl.status = %s
                """, (status,))
                total_count = cur.fetchone()['total_count']
                
                # Get paginated trips with DISTINCT or proper grouping
                cur.execute("""
                    SELECT DISTINCT 
                        v.registration_number,
                        c.name AS carrier_name,
                        r.origin,
                        r.destination,
                        tl.trip_id,
                        tl.log_time,
                        tl.status
                    FROM public.trip_logs tl
                    JOIN public.add_trip_col atc ON tl.trip_id = atc.trip_log_id
                    JOIN public.vehicles v ON tl.vehicle_id = v.id
                    JOIN public.carriers c ON atc.carrier_id = c.id
                    JOIN public.routes r ON tl.route_id = r.id
                    WHERE tl.status = %s
                    ORDER BY tl.log_time ASC
                    LIMIT %s OFFSET %s
                """, (status, per_page, offset))
                trips = cur.fetchall()
                
                # Format dates
                for trip in trips:
                    if trip['log_time']:
                        trip['log_time'] = trip['log_time'].isoformat()
                
                total_pages = (total_count + per_page - 1) // per_page
                
                return jsonify({
                    'status': status,
                    'data': trips,
                    'pagination': {
                        'page': page,
                        'per_page': per_page,
                        'total_count': total_count,
                        'total_pages': total_pages,
                        'has_next': page < total_pages,
                        'has_prev': page > 1
                    }
                }), 200
                
        except psycopg2.OperationalError as e:
            return jsonify({"error": f"Database connection failed: {str(e)}"}), 500
        except Exception as ex:
            return jsonify({"error": f"Database error: {str(ex)}"}), 500
        finally:
            if conn:
                conn.close()

    # ==================== TIME-BASED ANALYTICS ====================
    
    # Trip counts by time periods
    @app.route('/api/dashboard/trip-counts', methods=['GET'])
    def get_trip_counts():
        """
        Get trip counts for recent time periods (last month, last 6 months, last year)
        """
        conn = None
        try:
            conn = get_db()
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                # Last month count
                cur.execute("""
                    SELECT COUNT(*) as count
                    FROM public.trip_logs 
                    WHERE log_time >= DATE_TRUNC('month', CURRENT_DATE - INTERVAL '1 month')
                    AND log_time < DATE_TRUNC('month', CURRENT_DATE)
                """)
                last_month = cur.fetchone()['count']
                
                # Last 6 months count
                cur.execute("""
                    SELECT COUNT(*) as count
                    FROM public.trip_logs 
                    WHERE log_time >= CURRENT_DATE - INTERVAL '6 months'
                """)
                last_6_months = cur.fetchone()['count']
                
                # Last year count
                cur.execute("""
                    SELECT COUNT(*) as count
                    FROM public.trip_logs 
                    WHERE log_time >= CURRENT_DATE - INTERVAL '1 year'
                """)
                last_year = cur.fetchone()['count']
                
                # Total trips (all time)
                cur.execute("SELECT COUNT(*) as count FROM public.trip_logs")
                total_trips = cur.fetchone()['count']
                
                return jsonify({
                    'last_month': last_month,
                    'last_6_months': last_6_months,
                    'last_year': last_year,
                    'total_trips': total_trips
                }), 200
                
        except psycopg2.OperationalError as e:
            return jsonify({"error": f"Database connection failed: {str(e)}"}), 500
        except Exception as ex:
            return jsonify({"error": f"Database error: {str(ex)}"}), 500
        finally:
            if conn:
                conn.close()

    # Monthly trip data for charts
    @app.route('/api/dashboard/monthly-trips', methods=['GET'])
    def get_monthly_trips():
        """
        Get monthly trip counts for the last 12 months for line/bar charts
        """
        conn = None
        try:
            conn = get_db()
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("""
                    SELECT 
                        DATE_TRUNC('month', log_time) as month,
                        COUNT(*) as trip_count
                    FROM public.trip_logs 
                    WHERE log_time >= CURRENT_DATE - INTERVAL '12 months'
                    GROUP BY DATE_TRUNC('month', log_time)
                    ORDER BY month
                """)
                monthly_data = cur.fetchall()
                
                formatted_data = [
                    {
                        'month': row['month'].strftime('%Y-%m'),
                        'trip_count': row['trip_count']
                    }
                    for row in monthly_data
                ]
                
                return jsonify({
                    'data': formatted_data
                }), 200
                
        except psycopg2.OperationalError as e:
            return jsonify({"error": f"Database connection failed: {str(e)}"}), 500
        except Exception as ex:
            return jsonify({"error": f"Database error: {str(ex)}"}), 500
        finally:
            if conn:
                conn.close()

    # Monthly trip data by status for charts
    @app.route('/api/dashboard/monthly-trips-by-status', methods=['GET'])
    def get_monthly_trips_by_status():
        """
        Get monthly trip counts by status for the last 12 months
        """
        conn = None
        try:
            conn = get_db()
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("""
                    SELECT 
                        DATE_TRUNC('month', log_time) as month,
                        status,
                        COUNT(*) as trip_count
                    FROM public.trip_logs 
                    WHERE log_time >= CURRENT_DATE - INTERVAL '12 months'
                    GROUP BY DATE_TRUNC('month', log_time), status
                    ORDER BY month, status
                """)
                monthly_data = cur.fetchall()
                
                months = sorted(set(row['month'] for row in monthly_data))
                statuses = ['planned', 'started', 'approved', 'completed']
                
                formatted_data = []
                for month in months:
                    month_data = {
                        'month': month.strftime('%Y-%m'),
                        'total': 0
                    }
                    for status in statuses:
                        count = next((row['trip_count'] for row in monthly_data 
                                    if row['month'] == month and row['status'] == status), 0)
                        month_data[status] = count
                        month_data['total'] += count
                    formatted_data.append(month_data)
                
                return jsonify({
                    'data': formatted_data,
                    'statuses': statuses
                }), 200
                
        except psycopg2.OperationalError as e:
            return jsonify({"error": f"Database connection failed: {str(e)}"}), 500
        except Exception as ex:
            return jsonify({"error": f"Database error: {str(ex)}"}), 500
        finally:
            if conn:
                conn.close()

    # Daily trip data for recent period
    @app.route('/api/dashboard/daily-trips', methods=['GET'])
    def get_daily_trips():
        """
        Get daily trip counts for the last 30 days for detailed charts
        """
        conn = None
        try:
            conn = get_db()
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("""
                    SELECT 
                        DATE(log_time) as date,
                        COUNT(*) as trip_count
                    FROM public.trip_logs 
                    WHERE log_time >= CURRENT_DATE - INTERVAL '30 days'
                    GROUP BY DATE(log_time)
                    ORDER BY date
                """)
                daily_data = cur.fetchall()
                
                formatted_data = [
                    {
                        'date': row['date'].strftime('%Y-%m-%d'),
                        'trip_count': row['trip_count']
                    }
                    for row in daily_data
                ]
                
                return jsonify({
                    'data': formatted_data
                }), 200
                
        except psycopg2.OperationalError as e:
            return jsonify({"error": f"Database connection failed: {str(e)}"}), 500
        except Exception as ex:
            return jsonify({"error": f"Database error: {str(ex)}"}), 500
        finally:
            if conn:
                conn.close()

    # Daily trip data by status
    @app.route('/api/dashboard/daily-trips-by-status', methods=['GET'])
    def get_daily_trips_by_status():
        """
        Get daily trip counts by status for the last 30 days
        """
        conn = None
        try:
            conn = get_db()
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("""
                    SELECT 
                        DATE(log_time) as date,
                        status,
                        COUNT(*) as trip_count
                    FROM public.trip_logs 
                    WHERE log_time >= CURRENT_DATE - INTERVAL '30 days'
                    GROUP BY DATE(log_time), status
                    ORDER BY date, status
                """)
                daily_data = cur.fetchall()
                
                dates = sorted(set(row['date'] for row in daily_data))
                statuses = ['planned', 'started', 'approved', 'completed']
                
                formatted_data = []
                for date in dates:
                    date_data = {
                        'date': date.strftime('%Y-%m-%d'),
                        'total': 0
                    }
                    for status in statuses:
                        count = next((row['trip_count'] for row in daily_data 
                                    if row['date'] == date and row['status'] == status), 0)
                        date_data[status] = count
                        date_data['total'] += count
                    formatted_data.append(date_data)
                
                return jsonify({
                    'data': formatted_data,
                    'statuses': statuses
                }), 200
                
        except psycopg2.OperationalError as e:
            return jsonify({"error": f"Database connection failed: {str(e)}"}), 500
        except Exception as ex:
            return jsonify({"error": f"Database error: {str(ex)}"}), 500
        finally:
            if conn:
                conn.close()

    # Trip distribution by hour of day
    @app.route('/api/dashboard/hourly-distribution', methods=['GET'])
    def get_hourly_distribution():
        """
        Get trip distribution by hour of day for 24-hour chart
        """
        conn = None
        try:
            conn = get_db()
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("""
                    SELECT 
                        EXTRACT(HOUR FROM log_time) as hour,
                        COUNT(*) as trip_count
                    FROM public.trip_logs 
                    WHERE log_time >= CURRENT_DATE - INTERVAL '6 months'
                    GROUP BY EXTRACT(HOUR FROM log_time)
                    ORDER BY hour
                """)
                hourly_data = cur.fetchall()
                
                formatted_data = [
                    {
                        'hour': int(row['hour']),
                        'trip_count': row['trip_count']
                    }
                    for row in hourly_data
                ]
                
                return jsonify({
                    'data': formatted_data
                }), 200
                
        except psycopg2.OperationalError as e:
            return jsonify({"error": f"Database connection failed: {str(e)}"}), 500
        except Exception as ex:
            return jsonify({"error": f"Database error: {str(ex)}"}), 500
        finally:
            if conn:
                conn.close()

    # Hourly distribution by status
    @app.route('/api/dashboard/hourly-distribution-by-status', methods=['GET'])
    def get_hourly_distribution_by_status():
        """
        Get trip distribution by hour of day and status
        """
        conn = None
        try:
            conn = get_db()
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("""
                    SELECT 
                        EXTRACT(HOUR FROM log_time) as hour,
                        status,
                        COUNT(*) as trip_count
                    FROM public.trip_logs 
                    WHERE log_time >= CURRENT_DATE - INTERVAL '6 months'
                    GROUP BY EXTRACT(HOUR FROM log_time), status
                    ORDER BY hour, status
                """)
                hourly_data = cur.fetchall()
                
                hours = sorted(set(int(row['hour']) for row in hourly_data))
                statuses = ['planned', 'started', 'approved', 'completed']
                
                formatted_data = []
                for hour in hours:
                    hour_data = {
                        'hour': hour,
                        'total': 0
                    }
                    for status in statuses:
                        count = next((row['trip_count'] for row in hourly_data 
                                    if int(row['hour']) == hour and row['status'] == status), 0)
                        hour_data[status] = count
                        hour_data['total'] += count
                    formatted_data.append(hour_data)
                
                return jsonify({
                    'data': formatted_data,
                    'statuses': statuses
                }), 200
                
        except psycopg2.OperationalError as e:
            return jsonify({"error": f"Database connection failed: {str(e)}"}), 500
        except Exception as ex:
            return jsonify({"error": f"Database error: {str(ex)}"}), 500
        finally:
            if conn:
                conn.close()

    # Status distribution over time
    @app.route('/api/dashboard/status-trends', methods=['GET'])
    def get_status_trends():
        """
        Get trip status distribution for the last 6 months
        """
        conn = None
        try:
            conn = get_db()
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("""
                    SELECT 
                        DATE_TRUNC('month', log_time) as month,
                        status,
                        COUNT(*) as count
                    FROM public.trip_logs 
                    WHERE log_time >= CURRENT_DATE - INTERVAL '6 months'
                    GROUP BY DATE_TRUNC('month', log_time), status
                    ORDER BY month, status
                """)
                status_data = cur.fetchall()
                
                months = sorted(set(row['month'] for row in status_data))
                statuses = sorted(set(row['status'] for row in status_data))
                
                formatted_data = []
                for month in months:
                    month_data = {
                        'month': month.strftime('%Y-%m'),
                        'total': 0
                    }
                    for status in statuses:
                        count = next((row['count'] for row in status_data 
                                    if row['month'] == month and row['status'] == status), 0)
                        month_data[status] = count
                        month_data['total'] += count
                    formatted_data.append(month_data)
                
                return jsonify({
                    'data': formatted_data,
                    'statuses': statuses
                }), 200
                
        except psycopg2.OperationalError as e:
            return jsonify({"error": f"Database connection failed: {str(e)}"}), 500
        except Exception as ex:
            return jsonify({"error": f"Database error: {str(ex)}"}), 500
        finally:
            if conn:
                conn.close()

    # Recent trips with log_time
    @app.route('/api/dashboard/recent-trips', methods=['GET'])
    def get_recent_trips():
        """
        Get recent trips with log_time for activity feed
        """
        limit = request.args.get('limit', 20, type=int)
        
        conn = None
        try:
            conn = get_db()
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("""
                    SELECT DISTINCT 
                        tl.trip_id,
                        v.registration_number,
                        c.name AS carrier_name,
                        r.origin,
                        r.destination,
                        tl.status,
                        tl.log_time
                    FROM public.trip_logs tl
                    JOIN public.add_trip_col atc ON tl.trip_id = atc.trip_log_id
                    JOIN public.vehicles v ON tl.vehicle_id = v.id
                    JOIN public.carriers c ON atc.carrier_id = c.id
                    JOIN public.routes r ON tl.route_id = r.id
                    ORDER BY tl.log_time DESC
                    LIMIT %s
                """, (limit,))
                recent_trips = cur.fetchall()
                
                for trip in recent_trips:
                    if trip['log_time']:
                        trip['log_time'] = trip['log_time'].isoformat()
                
                return jsonify({
                    'data': recent_trips
                }), 200
                
        except psycopg2.OperationalError as e:
            return jsonify({"error": f"Database connection failed: {str(e)}"}), 500
        except Exception as ex:
            return jsonify({"error": f"Database error: {str(ex)}"}), 500
        finally:
            if conn:
                conn.close()

    # Peak hours analysis
    @app.route('/api/dashboard/peak-hours', methods=['GET'])
    def get_peak_hours():
        """
        Get peak hours analysis for the last 3 months
        """
        conn = None
        try:
            conn = get_db()
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("""
                    SELECT 
                        EXTRACT(HOUR FROM log_time) as hour,
                        COUNT(*) as trip_count,
                        ROUND(COUNT(*) * 100.0 / (SELECT COUNT(*) FROM public.trip_logs 
                             WHERE log_time >= CURRENT_DATE - INTERVAL '3 months'), 2) as percentage
                    FROM public.trip_logs 
                    WHERE log_time >= CURRENT_DATE - INTERVAL '3 months'
                    GROUP BY EXTRACT(HOUR FROM log_time)
                    ORDER BY trip_count DESC
                    LIMIT 5
                """)
                peak_hours = cur.fetchall()
                
                return jsonify({
                    'data': peak_hours
                }), 200
                
        except psycopg2.OperationalError as e:
            return jsonify({"error": f"Database connection failed: {str(e)}"}), 500
        except Exception as ex:
            return jsonify({"error": f"Database error: {str(ex)}"}), 500
        finally:
            if conn:
                conn.close()

    @app.route('/api/dashboard/timeframe-stats', methods=['GET'])
    def get_timeframe_stats():
        """
        Get trip counts for different timeframes (monthly, 3 months, 6 months, yearly)
        """
        conn = None
        try:
            conn = get_db()
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                # Current month
                cur.execute("""
                    SELECT COUNT(*) as count
                    FROM public.trip_logs 
                    WHERE log_time >= DATE_TRUNC('month', CURRENT_DATE)
                """)
                monthly = cur.fetchone()['count']
                
                # Last 3 months
                cur.execute("""
                    SELECT COUNT(*) as count
                    FROM public.trip_logs 
                    WHERE log_time >= CURRENT_DATE - INTERVAL '3 months'
                """)
                three_months = cur.fetchone()['count']
                
                # Last 6 months
                cur.execute("""
                    SELECT COUNT(*) as count
                    FROM public.trip_logs 
                    WHERE log_time >= CURRENT_DATE - INTERVAL '6 months'
                """)
                six_months = cur.fetchone()['count']
                
                # Last year
                cur.execute("""
                    SELECT COUNT(*) as count
                    FROM public.trip_logs 
                    WHERE log_time >= CURRENT_DATE - INTERVAL '1 year'
                """)
                yearly = cur.fetchone()['count']
                
                return jsonify({
                    'monthly': monthly,
                    'three_months': three_months,
                    'six_months': six_months,
                    'yearly': yearly
                }), 200
                
        except psycopg2.OperationalError as e:
            return jsonify({"error": f"Database connection failed: {str(e)}"}), 500
        except Exception as ex:
            return jsonify({"error": f"Database error: {str(ex)}"}), 500
        finally:
            if conn:
                conn.close()

    # Monthly trends endpoint
    @app.route('/api/dashboard/monthly-trends', methods=['GET'])
    def get_monthly_trends():
        """
        Get monthly trip counts for the last 6 months for trend chart
        """
        conn = None
        try:
            conn = get_db()
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("""
                    SELECT 
                        TO_CHAR(DATE_TRUNC('month', log_time), 'Mon') as month,
                        COUNT(*) as count
                    FROM public.trip_logs 
                    WHERE log_time >= CURRENT_DATE - INTERVAL '6 months'
                    GROUP BY DATE_TRUNC('month', log_time)
                    ORDER BY DATE_TRUNC('month', log_time)
                """)
                monthly_data = cur.fetchall()
                
                # If no data, return empty array with current month
                if not monthly_data:
                    current_month = datetime.now().strftime('%b')
                    monthly_data = [{'month': current_month, 'count': 0}]
                
                return jsonify(monthly_data), 200
                
        except psycopg2.OperationalError as e:
            return jsonify({"error": f"Database connection failed: {str(e)}"}), 500
        except Exception as ex:
            return jsonify({"error": f"Database error: {str(ex)}"}), 500
        finally:
            if conn:
                conn.close()


   # Ultra-optimized oldest trips API
    @app.route('/api/dashboard/oldest-trips', methods=['GET'])
    def get_oldest_trips():
        """
        Get trips sorted by time passed - ULTRA OPTIMIZED
        """
        limit = min(request.args.get('limit', 20, type=int), 50)  # Smaller limit for speed
        
        conn = None
        try:
            conn = get_db()
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                # Most optimized query - pre-calculate everything in SQL
                cur.execute("""
                    SELECT 
                        tl.trip_id,
                        v.registration_number,
                        COALESCE(c.name, 'Unknown') AS carrier_name,
                        r.origin,
                        r.destination,
                        tl.status,
                        TO_CHAR(tl.log_time, 'YYYY-MM-DD"T"HH24:MI:SS') as log_time,
                        CASE 
                            WHEN EXTRACT(EPOCH FROM (NOW() - tl.log_time)) > 86400 THEN 
                                (EXTRACT(EPOCH FROM (NOW() - tl.log_time))::int / 86400)::text || 'd ago'
                            WHEN EXTRACT(EPOCH FROM (NOW() - tl.log_time)) > 3600 THEN 
                                (EXTRACT(EPOCH FROM (NOW() - tl.log_time))::int / 3600)::text || 'h ago'
                            WHEN EXTRACT(EPOCH FROM (NOW() - tl.log_time)) > 60 THEN 
                                (EXTRACT(EPOCH FROM (NOW() - tl.log_time))::int / 60)::text || 'm ago'
                            ELSE 'Just now'
                        END as time_passed
                    FROM public.trip_logs tl
                    LEFT JOIN public.vehicles v 
                        ON v.id = tl.vehicle_id
                    LEFT JOIN public.routes r 
                        ON r.id = tl.route_id
                    LEFT JOIN public.add_trip_col atc 
                        ON atc.trip_log_id = tl.trip_id
                    LEFT JOIN public.carriers c 
                        ON c.id = atc.carrier_id
                    WHERE tl.log_time IS NOT NULL
                    ORDER BY tl.log_time ASC
                    LIMIT %s
                """, (limit,))

                
                trips = cur.fetchall()
                
                # Direct return - no processing needed
                return jsonify({
                    'data': trips
                }), 200
                
        except psycopg2.OperationalError as e:
            return jsonify({"error": f"Database connection failed: {str(e)}"}), 500
        except Exception as ex:
            return jsonify({"error": f"Database error: {str(ex)}"}), 500
        finally:
            if conn:
                conn.close()        