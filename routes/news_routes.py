# Update your Flask routes file with pagination support
# Replace the /api/news/list and /api/news/search endpoints with these updated versions

from flask import request, jsonify
from psycopg2.extras import RealDictCursor
import psycopg2

def register_news_routes(app, get_db):
    """
    Register News routes with the Flask app
    """

    @app.route('/api/news/save', methods=['POST'])
    def save_news():
        """
        Saves news content from TinyMCE to the database
        """
        data = request.get_json()
        
        # Get the HTML content and Title from the request
        news_content = data.get('content')
        news_title = data.get('title', 'Untitled News')

        if not news_content:
            return jsonify({"error": "No content provided"}), 400

        conn = None
        try:
            conn = get_db()
            with conn.cursor() as cur:
                # Insert the HTML string directly into the TEXT column
                cur.execute("""
                    INSERT INTO news_articles (title, content)
                    VALUES (%s, %s)
                    RETURNING id
                """, (news_title, news_content))
                
                new_id = cur.fetchone()[0]
                conn.commit()
                
                return jsonify({
                    "message": "News saved successfully",
                    "id": new_id
                }), 201
                
        except Exception as ex:
            if conn:
                conn.rollback()
            return jsonify({"error": f"Failed to save news: {str(ex)}"}), 500
        finally:
            if conn:
                conn.close()

    @app.route('/api/news/list', methods=['GET'])
    def get_news_list():
        """
        Get all saved news articles with pagination
        """
        limit = request.args.get('limit', 10, type=int)
        offset = request.args.get('offset', 0, type=int)
        
        # Ensure reasonable limits
        limit = min(limit, 100)
        
        conn = None
        try:
            conn = get_db()
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                # Get total count
                cur.execute("SELECT COUNT(*) as total FROM news_articles")
                total = cur.fetchone()['total']
                
                # Get paginated articles
                cur.execute("""
                    SELECT id, title, content, created_at 
                    FROM news_articles 
                    ORDER BY created_at DESC 
                    LIMIT %s OFFSET %s
                """, (limit, offset))
                articles = cur.fetchall()
                
                return jsonify({
                    "articles": articles,
                    "total": total,
                    "limit": limit,
                    "offset": offset
                }), 200
        except Exception as ex:
            return jsonify({"error": str(ex)}), 500
        finally:
            if conn:
                conn.close()

    @app.route('/api/news/<int:news_id>', methods=['GET'])
    def get_news_by_id(news_id):
        """
        Get a specific news article by ID
        """
        conn = None
        try:
            conn = get_db()
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("SELECT id, title, content, created_at FROM news_articles WHERE id = %s", (news_id,))
                news = cur.fetchone()
                
                if not news:
                    return jsonify({"error": "News article not found"}), 404
                    
                return jsonify(news), 200
        except Exception as ex:
            return jsonify({"error": str(ex)}), 500
        finally:
            if conn:
                conn.close()

    @app.route('/api/news/<int:news_id>', methods=['PUT'])
    def update_news(news_id):
        """
        Update a news article - moves it to top by updating timestamp
        """
        data = request.get_json()
        title = data.get('title')
        content = data.get('content')

        if not title or not content:
            return jsonify({"error": "Title and content are required"}), 400

        conn = None
        try:
            conn = get_db()
            with conn.cursor() as cur:
                # Check if the article exists
                cur.execute("SELECT id FROM news_articles WHERE id = %s", (news_id,))
                if not cur.fetchone():
                    return jsonify({"error": "News article not found"}), 404
                
                cur.execute("""
                    UPDATE news_articles 
                    SET title = %s, content = %s, created_at = NOW()
                    WHERE id = %s
                """, (title, content, news_id))
                
                conn.commit()
                
                return jsonify({
                    "message": "News article updated successfully"
                }), 200
                
        except Exception as ex:
            if conn:
                conn.rollback()
            return jsonify({"error": f"Failed to update news: {str(ex)}"}), 500
        finally:
            if conn:
                conn.close()

    @app.route('/api/news/<int:news_id>', methods=['DELETE'])
    def delete_news(news_id):
        """
        Delete a news article
        """
        conn = None
        try:
            conn = get_db()
            with conn.cursor() as cur:
                # Check if the article exists
                cur.execute("SELECT id FROM news_articles WHERE id = %s", (news_id,))
                if not cur.fetchone():
                    return jsonify({"error": "News article not found"}), 404
                
                # Delete the article
                cur.execute("DELETE FROM news_articles WHERE id = %s", (news_id,))
                
                conn.commit()
                
                return jsonify({
                    "message": "News article deleted successfully"
                }), 200
                
        except Exception as ex:
            if conn:
                conn.rollback()
            return jsonify({"error": f"Failed to delete news: {str(ex)}"}), 500
        finally:
            if conn:
                conn.close()

    @app.route('/api/news/search', methods=['GET'])
    def search_news():
        """
        Search news articles by title
        """
        search_term = request.args.get('q', '')
        
        if not search_term:
            return jsonify({"error": "Search term is required"}), 400

        conn = None
        try:
            conn = get_db()
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("""
                    SELECT id, title, content, created_at 
                    FROM news_articles 
                    WHERE title ILIKE %s 
                    ORDER BY created_at DESC
                """, (f'%{search_term}%',))
                news = cur.fetchall()
                return jsonify(news), 200
        except Exception as ex:
            return jsonify({"error": str(ex)}), 500
        finally:
            if conn:
                conn.close()


    # Add this new endpoint to your existing Flask routes
    @app.route('/api/news/testimonials', methods=['GET'])
    def get_latest_news():
        """
        Get latest 5 news articles for testimonials
        """
        conn = None
        try:
            conn = get_db()
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("""
                    SELECT id, title, content, created_at 
                    FROM news_articles 
                    ORDER BY created_at DESC 
                    LIMIT 5
                """)
                articles = cur.fetchall()
                
                return jsonify({
                    "articles": articles,
                    "total": len(articles)
                }), 200
        except Exception as ex:
            return jsonify({"error": str(ex)}), 500
        finally:
            if conn:
                conn.close()