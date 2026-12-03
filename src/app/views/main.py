from datetime import datetime
import csv
from io import StringIO
import json
import os
from threading import Thread

import cv2
from flask import Blueprint, Response, current_app, flash, jsonify, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required

from app.models.detection import Detection, db
from app.models.user import User

main_bp = Blueprint('main', __name__)


def _remove_uploaded_file(filename):
    """Safely remove an uploaded file from UPLOAD_FOLDER if it exists."""
    if not filename:
        return
    try:
        filepath = os.path.join(current_app.config['UPLOAD_FOLDER'], filename)
        if os.path.exists(filepath):
            os.remove(filepath)
    except Exception:
        pass


def _trigger_pipeline_async():
    """Run Databricks Silver/Gold table sync in background without blocking requests."""
    try:
        from app.services.db_service import trigger_pipeline_update
        Thread(target=trigger_pipeline_update, daemon=True).start()
    except Exception:
        pass


def _delete_single_detection_record(detection):
    """Delete one detection record and its image file, then trigger Lakehouse sync."""
    _remove_uploaded_file(detection.image_path)
    db.session.delete(detection)
    db.session.commit()
    _trigger_pipeline_async()


def _delete_bulk_detection_records(user_id, detection_type='all'):
    """Delete multiple detection records for a user and remove associated image files."""
    query = Detection.query.filter_by(user_id=user_id)
    if detection_type != 'all':
        query = query.filter_by(detection_type=detection_type)

    detections = query.all()
    for detection in detections:
        _remove_uploaded_file(detection.image_path)

    query.delete(synchronize_session=False)
    db.session.commit()
    _trigger_pipeline_async()
    return len(detections)

@main_bp.route('/')
def index():
    if current_user.is_authenticated:
        return redirect(url_for('main.dashboard'))
    return redirect(url_for('auth.login'))

@main_bp.route('/dashboard')
@login_required
def dashboard():
    # Lấy dữ liệu theo phân quyền (Admin thấy toàn bộ, User thấy của mình)
    if current_user.is_admin():
        detections = Detection.query.order_by(Detection.timestamp.desc()).all()
    else:
        detections = Detection.query.filter_by(user_id=current_user.id).order_by(Detection.timestamp.desc()).all()
        
    total_events = len(detections)
    total_in = sum(d.in_count or 0 for d in detections)
    total_out = sum(d.out_count or 0 for d in detections)
    current_occupancy = max(0, total_in - total_out)
    
    # Lưu lượng người đỉnh điểm (Peak crowd size)
    peak_crowd = max((d.current_count or len(d.get_objects_detected()) for d in detections), default=0)
    
    # Tổng số lượt phát hiện người
    total_people_detected = sum(d.current_count or len(d.get_objects_detected()) for d in detections)
    
    # Số lần kích hoạt cảnh báo quá tải
    alert_count = sum(1 for d in detections if d.alert_triggered or (d.density_level or '').upper() == 'CRITICAL')
    
    # Phân phối lưu lượng theo 24 giờ (0h - 23h) cho biểu đồ Line Chart
    hourly_people = [0] * 24
    hourly_in = [0] * 24
    hourly_out = [0] * 24
    
    # Phân phối cấp độ mật độ (Donut Chart)
    density_counts = {'LOW': 0, 'MODERATE': 0, 'HIGH': 0, 'CRITICAL': 0}
    
    # Phân phối theo 4 ca làm việc (Shift Bar Chart)
    shift_counts = {'Sáng (6h-12h)': 0, 'Chiều (12h-17h)': 0, 'Tối (17h-22h)': 0, 'Đêm (22h-6h)': 0}
    
    for d in detections:
        if d.timestamp:
            h = d.timestamp.hour
            p_count = d.current_count or len(d.get_objects_detected()) or 0
            hourly_people[h] += p_count
            hourly_in[h] += (d.in_count or 0)
            hourly_out[h] += (d.out_count or 0)
            
            if 6 <= h < 12:
                shift_counts['Sáng (6h-12h)'] += 1
            elif 12 <= h < 17:
                shift_counts['Chiều (12h-17h)'] += 1
            elif 17 <= h < 22:
                shift_counts['Tối (17h-22h)'] += 1
            else:
                shift_counts['Đêm (22h-6h)'] += 1
                
        lvl = (d.density_level or 'LOW').upper()
        if lvl in density_counts:
            density_counts[lvl] += 1
        else:
            density_counts['LOW'] += 1
            
    recent_events = detections[:8]
    
    return render_template('dashboard.html', 
                           total_events=total_events,
                           total_in=total_in,
                           total_out=total_out,
                           total_people_detected=total_people_detected,
                           current_occupancy=current_occupancy,
                           peak_crowd=peak_crowd,
                           alert_count=alert_count,
                           hourly_people=hourly_people,
                           hourly_in=hourly_in,
                           hourly_out=hourly_out,
                           density_counts=density_counts,
                           shift_counts=shift_counts,
                           recent_events=recent_events)

@main_bp.route('/api/generate_ai_report', methods=['POST'])
@login_required
def generate_ai_report():
    """Tự động tổng hợp và sinh báo cáo ca làm việc thông minh bằng AI"""
    try:
        detections = Detection.query.order_by(Detection.timestamp.desc()).all()
        
        total_records = len(detections)
        total_in = sum(d.in_count or 0 for d in detections)
        total_out = sum(d.out_count or 0 for d in detections)
        peak_crowd = max((d.current_count or 0 for d in detections), default=0)
        alerts = sum(1 for d in detections if d.alert_triggered or (d.density_level or '').upper() == 'CRITICAL')
        
        # Tìm giờ cao điểm nhất
        hour_counter = [0] * 24
        for d in detections:
            if d.timestamp:
                hour_counter[d.timestamp.hour] += (d.current_count or 0)
        peak_hour = hour_counter.index(max(hour_counter)) if any(hour_counter) else 17
        
        now_str = datetime.now().strftime('%d/%m/%Y %H:%M')
        
        report_text = f"""### 📋 BÁO CÁO TỔNG QUAN LƯU LƯỢNG ĐÁM ĐÔNG & AN NINH
**Thời gian xuất báo cáo:** {now_str}  
**Hệ thống:** SmartCrowd AI Intelligence Platform (YOLOv11m + Databricks Lakehouse)  
**Phân quyền kiểm toán:** {current_user.username} ({current_user.role.upper()})

---

#### 1. Các Chỉ Số Lưu Lượng Trọng Yếu (KPIs):
- **Tổng số phiên giám sát ghi nhận:** `{total_records}` sự kiện.
- **Tổng lượt người đi vào (IN):** `{total_in}` lượt.
- **Tổng lượt người đi ra (OUT):** `{total_out}` lượt.
- **Lưu lượng hiện diện ước tính (Net Occupancy):** `{max(0, total_in - total_out)}` người.
- **Mật độ người tập trung cao nhất (Peak Density):** `{peak_crowd}` người/khung hình.
- **Khung giờ cao điểm nhất trong ngày:** `{peak_hour:02d}:00 - {peak_hour+1:02d}:00`.

#### 2. Đánh Giá An Toàn & Cảnh Báo Mật Độ:
- **Số lần vượt ngưỡng an toàn (Overcrowded Incidents):** `{alerts}` lần.
- **Mức độ tuân thủ quy định giãn cách:** {'🟢 Rất Tốt (Không có vi phạm)' if alerts == 0 else f'⚠️ Cần chú ý (Ghi nhận {alerts} lần vượt ngưỡng)'}.

#### 3. Khuyến Nghị Vận Hành Từ Hệ Thống AI:
1. **Phân bổ nhân sự:** Tăng cường 1-2 nhân viên giám sát tại khu vực cổng chính vào khung giờ cao điểm ({peak_hour:02d}:00).
2. **Điều phối luồng di chuyển:** Duy trì vạch kẻ hướng dẫn một chiều tại các cửa ngõ có tỷ lệ In/Out chênh lệch lớn.
3. **Đồng bộ hóa dữ liệu:** Toàn bộ log dữ liệu trên đã được nạp vào tầng **Bronze** và phân tích tại tầng **Gold** trên **Databricks Unity Catalog**.

*Báo cáo được tự động khởi tạo bởi SmartCrowd Analytics Engine.*"""

        return jsonify({'success': True, 'report': report_text})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@main_bp.route('/history')
@login_required
def history():
    page = request.args.get('page', 1, type=int)
    per_page = 10
    
    detections = Detection.query.filter_by(user_id=current_user.id)\
                               .order_by(Detection.timestamp.desc())\
                               .paginate(page=page, per_page=per_page, error_out=False)
    
    return render_template('history.html', detections=detections)

@main_bp.route('/api/detection-details/<int:detection_id>')
@login_required
def get_detection_details(detection_id):
    detection = Detection.query.filter_by(id=detection_id, user_id=current_user.id).first()
    if not detection:
        return jsonify({'success': False, 'error': 'Detection not found'}), 404
    
    # Get and process objects
    raw_objects = detection.get_objects_detected()
    processed_objects = []
    
    for obj in raw_objects:
        if isinstance(obj, dict):
            processed_objects.append(obj)
        elif isinstance(obj, str):
            try:
                parsed_obj = json.loads(obj)
                processed_objects.append(parsed_obj)
            except Exception:
                processed_objects.append({
                    'en': obj,
                    'vi': obj,
                    'confidence': 'N/A'
                })
        else:
            processed_objects.append({
                'en': str(obj),
                'vi': str(obj),
                'confidence': 'N/A'
            })
    
    # Check for annotated image (image with detection results)
    annotated_image_url = None
    if detection.image_path:
        base_filename, extension = os.path.splitext(detection.image_path)
        annotated_filename = f"annotated_{base_filename}{extension}"
        annotated_path = os.path.join(current_app.config['UPLOAD_FOLDER'], annotated_filename)
        
        if os.path.exists(annotated_path):
            annotated_image_url = url_for('detection.uploaded_file', filename=annotated_filename)
        else:
            annotated_image_url = url_for('detection.uploaded_file', filename=detection.image_path)
    
    return jsonify({
        'success': True,
        'detection_type': detection.detection_type,
        'timestamp': detection.timestamp.strftime('%Y-%m-%d %H:%M:%S'),
        'processing_time': detection.processing_time,
        'image_url': url_for('detection.uploaded_file', filename=detection.image_path) if detection.image_path else None,
        'annotated_image_url': annotated_image_url,
        'objects': processed_objects
    })

@main_bp.route('/api/delete-detection/<int:detection_id>', methods=['DELETE'])
@main_bp.route('/api/detection/<int:detection_id>/delete', methods=['DELETE'])
@login_required
def delete_detection_api(detection_id):
    detection = Detection.query.filter_by(id=detection_id, user_id=current_user.id).first()
    if not detection:
        return jsonify({'success': False, 'error': 'Detection not found'}), 404
    
    try:
        _delete_single_detection_record(detection)
        return jsonify({'success': True, 'message': 'Detection deleted successfully'})
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500

@main_bp.route('/api/delete-all-detections', methods=['DELETE'])
@main_bp.route('/api/detections/delete-all', methods=['DELETE'])
@login_required
def delete_all_detections_api():
    detection_type = request.args.get('type', 'all')
    try:
        _delete_bulk_detection_records(current_user.id, detection_type=detection_type)
        return jsonify({'success': True, 'message': f'All {detection_type} detections deleted successfully'})
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500

@main_bp.route('/api/export-detection/<int:detection_id>')
@login_required
def export_single_detection(detection_id):
    try:
        detection = Detection.query.filter_by(id=detection_id, user_id=current_user.id).first()
        if not detection:
            return jsonify({'success': False, 'error': 'Detection not found'}), 404
        
        # Get objects
        objects = detection.get_objects_detected()
        
        # Create CSV content
        output = StringIO()
        writer = csv.writer(output)
        
        # Write header
        writer.writerow(['Detection Details'])
        writer.writerow(['ID', detection.id])
        writer.writerow(['Type', detection.detection_type])
        writer.writerow(['Timestamp', detection.timestamp.strftime('%Y-%m-%d %H:%M:%S')])
        writer.writerow(['Processing Time (s)', detection.processing_time or 0])
        writer.writerow(['Objects Count', len(objects)])
        writer.writerow([])
        writer.writerow(['Detected Objects'])
        writer.writerow(['No.', 'English Name', 'Vietnamese Name', 'Confidence (%)'])
        
        # Write objects - handle different formats like in details API
        for i, obj in enumerate(objects, 1):
            object_name = ''
            vietnamese_name = ''
            confidence = 'N/A'
            
            if obj and isinstance(obj, dict):
                # Handle different object formats
                if 'class' in obj and 'name' in obj and 'confidence' in obj:
                    # Object Detection format: {class: 'airplane', name: {...}, confidence: 0.91}
                    object_name = obj.get('class', 'Unknown')
                    if isinstance(obj.get('name'), dict):
                        vietnamese_name = obj['name'].get('vi') or obj['name'].get('en') or obj.get('class', 'Unknown')
                    else:
                        vietnamese_name = obj.get('name') or obj.get('class', 'Unknown')
                    confidence = obj.get('confidence')
                    if confidence and isinstance(confidence, (int, float)):
                        confidence = f"{(confidence * 100):.1f}"
                    else:
                        confidence = 'N/A'
                elif 'name' in obj and 'hex' in obj and 'percentage' in obj:
                    # Color Detection format: {name: 'Dark Gray', hex: '#2c3240', percentage: 5.26}
                    object_name = obj.get('name', 'Unknown')
                    vietnamese_name = obj.get('name', 'Unknown')
                    percentage = obj.get('percentage')
                    confidence = f"{percentage:.1f}" if percentage else 'N/A'
                elif 'en' in obj or 'vi' in obj:
                    # Standard format: {en: 'Person', vi: 'Người', confidence: 95.2}
                    object_name = obj.get('en') or obj.get('name') or obj.get('class_name') or obj.get('label') or 'Unknown'
                    vietnamese_name = obj.get('vi') or obj.get('name') or obj.get('class_name') or obj.get('label') or 'Unknown'
                    confidence = obj.get('confidence') or obj.get('score') or obj.get('probability') or 'N/A'
                else:
                    # Fallback
                    object_name = obj.get('name') or obj.get('class') or obj.get('label') or str(obj)
                    vietnamese_name = obj.get('name') or obj.get('class') or obj.get('label') or str(obj)
                    confidence = obj.get('confidence') or obj.get('score') or obj.get('percentage') or 'N/A'
            elif isinstance(obj, str):
                object_name = obj
                vietnamese_name = obj
                confidence = 'N/A'
            else:
                object_name = str(obj)
                vietnamese_name = str(obj)
                confidence = 'N/A'
            
            writer.writerow([i, object_name, vietnamese_name, confidence])
        
        # Create response
        output.seek(0)
        response = Response(output.getvalue(), mimetype='text/csv')
        response.headers['Content-Disposition'] = f'attachment; filename=detection_{detection_id}_details.csv'
        
        return response
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@main_bp.route('/api/export-detections')
@login_required
def export_detections():
    try:
        # Get all user detections
        detections = Detection.query.filter_by(user_id=current_user.id).order_by(Detection.timestamp.desc()).all()
        
        # Create CSV content
        output = StringIO()
        writer = csv.writer(output)
        
        # Write header
        writer.writerow(['ID', 'Loại Giám Sát', 'Thời Gian', 'Thời Gian Xử Lý (s)', 'Số Người Hiện Diện', 'Lượt Vào (IN)', 'Lượt Ra (OUT)', 'Mật Độ', 'Cảnh Báo Quá Tải'])
        
        # Write data
        for detection in detections:
            writer.writerow([
                detection.id,
                detection.detection_type,
                detection.timestamp.strftime('%Y-%m-%d %H:%M:%S') if detection.timestamp else '',
                detection.processing_time or 0,
                detection.current_count or len(detection.get_objects_detected()),
                detection.in_count or 0,
                detection.out_count or 0,
                detection.density_level or 'LOW',
                'CÓ' if detection.alert_triggered else 'KHÔNG'
            ])
        
        # Create response
        output.seek(0)
        response = Response(output.getvalue(), mimetype='text/csv')
        response.headers['Content-Disposition'] = 'attachment; filename=detection_history.csv'
        
        return response
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@main_bp.route('/activity')
@login_required
def activity():
    if not current_user.is_admin():
        flash('Access denied. Admin privileges required.', 'error')
        return redirect(url_for('main.dashboard'))
    
    # Get all recent activities
    recent_detections = Detection.query.order_by(Detection.timestamp.desc()).limit(50).all()
    recent_users = User.query.order_by(User.last_login.desc()).limit(20).all()
    
    return render_template('activity.html', 
                         recent_detections=recent_detections,
                         recent_users=recent_users)

@main_bp.route('/settings')
@login_required
def settings():
    return render_template('settings.html')

@main_bp.route('/api/recent-detections')
def api_recent_detections():
    """Get recent detections for display"""
    detection_type = request.args.get('type', 'all')
    
    query = Detection.query
    try:
        if current_user.is_authenticated:
            query = query.filter_by(user_id=current_user.id)
        else:
            query = query.filter_by(user_id=1)
    except Exception:
        query = query.filter_by(user_id=1)
    
    if detection_type != 'all':
        query = query.filter_by(detection_type=detection_type)
    
    recent_detections = query.order_by(Detection.timestamp.desc()).limit(12).all()
    
    detections_data = []
    for detection in recent_detections:
        detections_data.append({
            'id': detection.id,
            'image_path': detection.image_path,
            'detection_type': detection.detection_type,
            'processing_time': detection.processing_time,
            'timestamp': detection.timestamp.isoformat(),
            'objects_detected': detection.objects_detected,
            'confidence_scores': detection.confidence_scores,
            'dominant_info': None,
            'confidence': 0
        })
    
    return jsonify({
        'success': True,
        'detections': detections_data,
        'count': len(detections_data)
    })

@main_bp.route('/api/users/<int:user_id>/toggle-admin', methods=['POST'])
@login_required
def toggle_user_admin(user_id):
    """Toggle admin rights for a user"""
    if not current_user.is_admin():
        return jsonify({'success': False, 'error': 'Admin access required'}), 403
    
    if user_id == current_user.id:
        return jsonify({'success': False, 'error': 'Cannot modify your own admin rights'}), 400
    
    user = User.query.get(user_id)
    if not user:
        return jsonify({'success': False, 'error': 'User not found'}), 404
    
    try:
        data = request.get_json() or {}
        make_admin = bool(data.get('make_admin', False))
        user.role = 'admin' if make_admin else 'user'
        db.session.commit()
        db.session.refresh(user)
        
        action = 'granted' if make_admin else 'removed'
        return jsonify({
            'success': True, 
            'message': f'Admin rights {action} successfully',
            'user_role': user.role,
            'user_is_admin': user.is_admin(),
            'make_admin_received': make_admin
        })
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500

@main_bp.route('/api/users/<int:user_id>/delete', methods=['DELETE'])
@login_required
def delete_user_account(user_id):
    """Delete user account and all associated data"""
    if not current_user.is_admin():
        return jsonify({'success': False, 'error': 'Admin access required'}), 403
    
    if user_id == current_user.id:
        return jsonify({'success': False, 'error': 'Cannot delete your own account'}), 400
    
    user = User.query.get(user_id)
    if not user:
        return jsonify({'success': False, 'error': 'User not found'}), 404
    
    try:
        deleted_detections = _delete_bulk_detection_records(user_id)
        db.session.delete(user)
        db.session.commit()
        
        return jsonify({
            'success': True, 
            'message': f'Account for "{user.username}" deleted successfully',
            'deleted_detections': deleted_detections,
            'deleted_files': deleted_detections
        })
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500

@main_bp.route('/api/profile/update', methods=['POST'])
@login_required
def update_profile():
    """Update user profile information"""
    try:
        data = request.get_json() or {}
        
        birth_date = data.get('birth_date')
        if birth_date:
            try:
                current_user.birth_date = datetime.strptime(birth_date, '%Y-%m-%d').date()
            except ValueError:
                return jsonify({'success': False, 'error': 'Invalid birth date format'}), 400
        
        location = data.get('location')
        if location is not None:
            current_user.location = location.strip() if location.strip() else None
        
        db.session.commit()
        
        return jsonify({
            'success': True, 
            'message': 'Profile updated successfully',
            'birth_date': current_user.birth_date.strftime('%Y-%m-%d') if current_user.birth_date else None,
            'location': current_user.location
        })
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500

@main_bp.route('/api/detection/<int:detection_id>/download')
@login_required
def download_detection_image(detection_id):
    """Download detection image with bounding boxes"""
    try:
        detection = Detection.query.filter_by(
            id=detection_id,
            user_id=current_user.id
        ).first()
        
        if not detection:
            return jsonify({'error': 'Detection not found'}), 404
        
        # Get image path
        image_path = os.path.join(current_app.config['UPLOAD_FOLDER'], detection.image_path)
        
        if not os.path.exists(image_path):
            return jsonify({'error': 'Image file not found'}), 404
        
        # Load original image
        img = cv2.imread(image_path)
        
        if img is None:
            return jsonify({'error': 'Cannot load image'}), 500
        
        # Get detection results
        objects_detected = detection.get_objects_detected()
        confidence_scores = detection.get_confidence_scores()
        
        # Draw bounding boxes on image
        annotated_img = _draw_detection_boxes(img, objects_detected, confidence_scores)
        
        # Create temporary file for annotated image
        temp_filename = f'annotated_{detection_id}_{detection.detection_type}.jpg'
        temp_path = os.path.join(current_app.config['UPLOAD_FOLDER'], temp_filename)
        cv2.imwrite(temp_path, annotated_img)
        
        return send_file(
            temp_path,
            as_attachment=True,
            download_name=f'detection_{detection_id}_{detection.detection_type}_annotated.jpg'
        )
        
    except Exception as e:
        return jsonify({'error': str(e)}), 500

def _draw_detection_boxes(img, objects_detected, confidence_scores):
    """Draw simple labels with object names and confidence on image"""
    annotated_img = img.copy()
    
    # Add title at the top
    cv2.putText(annotated_img, "Detection Results", (10, 30), 
               cv2.FONT_HERSHEY_SIMPLEX, 1, (255, 255, 255), 2)
    
    # Draw object names and confidence
    y_position = 70
    for i, (obj, confidence) in enumerate(zip(objects_detected, confidence_scores)):
        # Handle different object formats
        if isinstance(obj, dict):
            if 'name' in obj and isinstance(obj['name'], dict):
                # Upload detection format (new)
                name_dict = obj['name']
                label = name_dict.get('en', name_dict.get('vi', f'Object {i+1}'))
            elif 'name' in obj:
                # Camera detection format
                label = obj.get('name', f'Object {i+1}')
            elif 'en' in obj or 'vi' in obj:
                # Old format
                label = obj.get('en', obj.get('vi', f'Object {i+1}'))
            else:
                # Fallback
                label = obj.get('class', f'Object {i+1}')
        elif isinstance(obj, str):
            # Simple string format
            label = obj
        else:
            # Other format - skip
            continue
        
        # Create label text
        confidence_percent = f"{confidence * 100:.1f}"
        label_text = f"{i+1}. {label}: {confidence_percent}%"
        
        # Draw text
        cv2.putText(annotated_img, label_text, (10, y_position), 
                   cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 0), 2)
        
        y_position += 30
    
    return annotated_img

