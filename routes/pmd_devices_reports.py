from flask import request, jsonify, send_file
from psycopg2.extras import RealDictCursor
from datetime import datetime
from io import BytesIO
import psycopg2

def register_pmd_routes(app, get_db):
    """
    Register PMD devices routes with the Flask app
    """
    
    #-------------------------
    # pmd with vehicle reg no  
    #-------------------------

    # Main PMD devices endpoint
    @app.route('/api/reports/pmd-devices', methods=['GET'])
    def get_pmd_devices():
        """
        Get list of PMD devices with vehicle registration numbers and other details
        Returns: Vehicle Reg #, PMD IMEI#, Sim1, Sim2, Tracker Model, Configuration date
        """
        # Get pagination parameters
        page = request.args.get('page', 1, type=int)
        per_page = request.args.get('per_page', 10, type=int)
        
        # Calculate offset
        offset = (page - 1) * per_page
        
        conn = None
        try:
            conn = get_db()
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                # Get total count
                cur.execute("""
                    SELECT COUNT(*) as total_count 
                    FROM pmd_devices AS d
                    JOIN vehicles AS v ON v.id = d.vehicle_id
                """)
                total_count = cur.fetchone()['total_count']
                
                # Get paginated devices
                cur.execute("""
                    SELECT 
                        v.registration_number,
                        d.imei, 
                        d.sim1_number, 
                        d.sim2_number,
                        d.tracker_model, 
                        d.configuration_date
                    FROM pmd_devices AS d
                    JOIN vehicles AS v ON v.id = d.vehicle_id
                    ORDER BY d.configuration_date DESC, v.registration_number, d.imei
                    LIMIT %s OFFSET %s
                """, (per_page, offset))
                devices = cur.fetchall()
                
                # Calculate pagination info
                total_pages = (total_count + per_page - 1) // per_page
                
                return jsonify({
                    'data': devices,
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

    # Stats endpoint
    @app.route('/api/reports/pmd-devices/stats', methods=['GET'])
    def get_pmd_devices_stats():
        """
        Get statistics for PMD devices
        Returns: Total PMDs, configured this month, last 6 months, last year
        """
        conn = None
        try:
            conn = get_db()
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                # Total PMDs
                cur.execute("""
                    SELECT COUNT(*) as total_pmds 
                    FROM pmd_devices AS d
                    JOIN vehicles AS v ON v.id = d.vehicle_id
                """)
                total_pmds = cur.fetchone()['total_pmds']
                
                # This month
                cur.execute("""
                    SELECT COUNT(*) as configured_this_month
                    FROM pmd_devices AS d
                    JOIN vehicles AS v ON v.id = d.vehicle_id
                    WHERE d.configuration_date >= DATE_TRUNC('month', CURRENT_DATE)
                """)
                this_month = cur.fetchone()['configured_this_month']
                
                # Last 6 months
                cur.execute("""
                    SELECT COUNT(*) as configured_last_6_months
                    FROM pmd_devices AS d
                    JOIN vehicles AS v ON v.id = d.vehicle_id
                    WHERE d.configuration_date >= CURRENT_DATE - INTERVAL '6 months'
                """)
                last_6_months = cur.fetchone()['configured_last_6_months']
                
                # Last year
                cur.execute("""
                    SELECT COUNT(*) as configured_last_year
                    FROM pmd_devices AS d
                    JOIN vehicles AS v ON v.id = d.vehicle_id
                    WHERE d.configuration_date >= CURRENT_DATE - INTERVAL '1 year'
                """)
                last_year = cur.fetchone()['configured_last_year']
                
                return jsonify({
                    'total_pmds': total_pmds,
                    'configured_this_month': this_month,
                    'configured_last_6_months': last_6_months,
                    'configured_last_year': last_year
                }), 200
                
        except psycopg2.OperationalError as e:
            return jsonify({"error": f"Database connection failed: {str(e)}"}), 500
        except Exception as ex:
            return jsonify({"error": f"Database error: {str(ex)}"}), 500
        finally:
            if conn:
                conn.close()

    # SIMPLE WORKING EXPORT ENDPOINT
    @app.route('/api/reports/pmd-devices/export', methods=['GET'])
    def export_pmd_devices():
        """
        Simple working export endpoint
        """
        conn = None
        try:
            conn = get_db()
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("""
                    SELECT 
                        v.registration_number,
                        d.imei, 
                        d.sim1_number, 
                        d.sim2_number,
                        d.tracker_model, 
                        TO_CHAR(d.configuration_date, 'YYYY-MM-DD') as configuration_date
                    FROM pmd_devices AS d
                    JOIN vehicles AS v ON v.id = d.vehicle_id
                    ORDER BY d.configuration_date DESC
                """)
                devices = cur.fetchall()
                
                if not devices:
                    return jsonify({"error": "No data available to export"}), 404
                
                # Build CSV manually
                csv_content = "Vehicle Registration,IMEI Number,SIM 1,SIM 2,Tracker Model,Configuration Date\n"
                
                for device in devices:
                    csv_content += f"{device['registration_number']},{device['imei']},{device['sim1_number']},{device['sim2_number']},{device['tracker_model']},{device['configuration_date']}\n"
                
                # Convert to bytes
                output = BytesIO(csv_content.encode('utf-8'))
                filename = f"pmd-devices-export-{datetime.now().strftime('%Y-%m-%d')}.csv"
                
                return send_file(
                    output,
                    as_attachment=True,
                    download_name=filename,
                    mimetype='text/csv'
                )
                    
        except Exception as ex:
            print(f"CSV Export error: {str(ex)}")
            return jsonify({"error": f"CSV Export failed: {str(ex)}"}), 500
        finally:
            if conn:
                conn.close()