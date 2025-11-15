import mysql.connector
from mysql.connector import Error
import configparser
import datetime
from datetime import timedelta
import time
import threading
import matplotlib
matplotlib.use('TkAgg')
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
import tkinter as tk
from tkinter import ttk, messagebox
from matplotlib.patches import Patch


# ==================== DATABASE MANAGER ====================
class DatabaseManager:
    def __init__(self, config_file='config.ini'):
        self.config = self._load_config(config_file)
        self.connection = None
        
    def _load_config(self, config_file):
        """Load database configuration with error handling"""
        config = configparser.ConfigParser()
        try:
            files_read = config.read(config_file)
            if not files_read:
                print(f"Warning: {config_file} not found, using defaults")
                return self._get_default_config()
            
            if not config.has_section('mysql'):
                raise ValueError("Config file missing [mysql] section")
                
            return {
                'host': config.get('mysql', 'host', fallback='localhost'),
                'database': config.get('mysql', 'database', fallback='traffic_management'),
                'user': config.get('mysql', 'user', fallback='root'),
                'password': config.get('mysql', 'password', fallback='')
            }
        except Exception as e:
            print(f"Config error: {e}. Using defaults.")
            return self._get_default_config()
    
    def _get_default_config(self):
        """Return default database configuration"""
        return {
            'host': 'localhost',
            'database': 'traffic_management',
            'user': 'root',
            'password': '1234'
        }
    
    def connect(self):
        """Connect to MySQL database"""
        try:
            self.connection = mysql.connector.connect(**self.config)
            if self.connection.is_connected():
                db_info = self.connection.get_server_info()
                print(f"Connected to MySQL Server version {db_info}")
                return True
        except Error as e:
            print(f"Error connecting to MySQL: {e}")
            return False
        return False
    
    def execute_query(self, query, params=None):
        """Execute a query and return cursor"""
        if not self.connection or not self.connection.is_connected():
            print("Database not connected")
            return None
            
        cursor = self.connection.cursor(dictionary=True)
        try:
            if params:
                cursor.execute(query, params)
            else:
                cursor.execute(query)
            self.connection.commit()
            return cursor
        except Error as e:
            print(f"Query error: {e}")
            self.connection.rollback()
            return None
    
    def fetch_all(self, query, params=None):
        """Fetch all results from query"""
        cursor = self.execute_query(query, params)
        if cursor:
            try:
                return cursor.fetchall()
            except Error as e:
                print(f"Fetch error: {e}")
                return []
        return []
    
    def close(self):
        """Close database connection"""
        if self.connection and self.connection.is_connected():
            self.connection.close()
            print("Database connection closed")


# ==================== TRAFFIC SIGNAL CONTROLLER ====================
class TrafficSignalController:
    def __init__(self, db_manager):
        self.db = db_manager
        self.min_green_time = 30
        self.max_green_time = 120
        self.emergency_extension = 60
        
    def calculate_signal_duration(self, intersection_id):
        """Calculate optimal signal duration based on traffic density"""
        query = """
            SELECT vehicle_count, congestion_level 
            FROM traffic_data 
            WHERE intersection_id = %s 
            ORDER BY timestamp DESC LIMIT 1
        """
        data = self.db.fetch_all(query, (intersection_id,))
        
        if not data:
            return self.min_green_time
        
        vehicle_count = data[0]['vehicle_count']
        congestion = data[0]['congestion_level']
        
        base_time = self.min_green_time
        
        congestion_map = {
            'low': base_time,
            'medium': base_time + 20,
            'high': base_time + 40,
            'critical': self.max_green_time
        }
        
        duration = congestion_map.get(congestion, base_time)
        return min(duration, self.max_green_time)
    
    def check_emergency_priority(self, intersection_id, radius_km=1.0):
        """Check if emergency vehicle is within radius of intersection"""
        query = """
            SELECT ev.vehicle_id, ev.vehicle_type, ev.priority_level,
                   (6371 * acos(
                       cos(radians(i.latitude)) * cos(radians(ev.latitude)) * 
                       cos(radians(ev.longitude) - radians(i.longitude)) + 
                       sin(radians(i.latitude)) * sin(radians(ev.latitude))
                   )) AS distance
            FROM emergency_vehicles ev
            CROSS JOIN intersections i
            WHERE ev.status = 'responding' 
            AND i.intersection_id = %s
            HAVING distance < %s
            ORDER BY ev.priority_level DESC, distance ASC
            LIMIT 1
        """
        try:
            emergency = self.db.fetch_all(query, (intersection_id, radius_km))
            return len(emergency) > 0
        except Exception as e:
            print(f"Emergency check error: {e}")
            return False
    
    def update_signal_timing(self, intersection_id):
        """Main method to update signal timing"""
        try:
            base_duration = self.calculate_signal_duration(intersection_id)
            has_emergency = self.check_emergency_priority(intersection_id)
            
            if has_emergency:
                final_duration = base_duration + self.emergency_extension
                reason = "Emergency vehicle priority"
            else:
                final_duration = base_duration
                reason = "Traffic density based"
            
            # Log signal change
            log_query = """
                INSERT INTO signal_history 
                (intersection_id, timestamp, signal_duration, reason, emergency_override)
                VALUES (%s, %s, %s, %s, %s)
            """
            self.db.execute_query(log_query, (
                intersection_id,
                datetime.datetime.now(),
                final_duration,
                reason,
                has_emergency
            ))
            
            # Update intersection status
            update_query = """
                UPDATE intersections 
                SET current_status = 'green', last_updated = %s 
                WHERE intersection_id = %s
            """
            self.db.execute_query(update_query, (
                datetime.datetime.now(), 
                intersection_id
            ))
            
            return final_duration, has_emergency
            
        except Exception as e:
            print(f"Signal update error: {e}")
            return self.min_green_time, False


# ==================== ACCIDENT DETECTION SYSTEM ====================
class AccidentDetectionSystem:
    def __init__(self, db_manager):
        self.db = db_manager
        
    def detect_accident(self, intersection_id, speed_drop_threshold=50):
        """Detect potential accident based on sudden speed drops"""
        query = """
            SELECT avg_speed, timestamp 
            FROM traffic_data 
            WHERE intersection_id = %s 
            ORDER BY timestamp DESC LIMIT 10
        """
        data = self.db.fetch_all(query, (intersection_id,))
        
        if len(data) < 2:
            return False, None
        
        recent_speed = data[0]['avg_speed'] or 0
        prev_speeds = [d['avg_speed'] for d in data[1:] if d['avg_speed']]
        
        if not prev_speeds:
            return False, None
            
        avg_prev_speed = sum(prev_speeds) / len(prev_speeds)
        
        if avg_prev_speed - recent_speed > speed_drop_threshold:
            severity = self._classify_severity(avg_prev_speed - recent_speed)
            return True, severity
        
        return False, None
    
    def _classify_severity(self, speed_difference):
        """Classify accident severity"""
        if speed_difference < 30:
            return 'minor'
        elif speed_difference < 50:
            return 'moderate'
        elif speed_difference < 70:
            return 'severe'
        else:
            return 'critical'
    
    def report_accident(self, intersection_id, severity, description=""):
        """Report accident to database"""
        loc_query = """
            SELECT latitude, longitude 
            FROM intersections 
            WHERE intersection_id = %s
        """
        location = self.db.fetch_all(loc_query, (intersection_id,))
        
        if not location:
            print("Intersection not found")
            return False
        
        insert_query = """
            INSERT INTO accidents 
            (intersection_id, timestamp, severity, latitude, longitude, description, status)
            VALUES (%s, %s, %s, %s, %s, %s, 'reported')
        """
        self.db.execute_query(insert_query, (
            intersection_id,
            datetime.datetime.now(),
            severity,
            location[0]['latitude'],
            location[0]['longitude'],
            description
        ))
        
        print(f"Accident reported at intersection {intersection_id} - Severity: {severity}")
        return True


# ==================== DATA VISUALIZER ====================
class TrafficVisualizer:
    def __init__(self, db_manager):
        self.db = db_manager
    
    def plot_vehicle_count_by_location(self, hours=24):
        """Plot vehicle count across intersections"""
        cutoff_time = datetime.datetime.now() - timedelta(hours=hours)
        
        query = """
            SELECT i.name, AVG(t.vehicle_count) as avg_vehicles
            FROM traffic_data t
            JOIN intersections i ON t.intersection_id = i.intersection_id
            WHERE t.timestamp > %s
            GROUP BY i.intersection_id, i.name
            ORDER BY avg_vehicles DESC
        """
        data = self.db.fetch_all(query, (cutoff_time,))
        
        if not data:
            print("No data available")
            messagebox.showinfo("Info", "No traffic data available for visualization")
            return
        
        locations = [d['name'] for d in data]
        counts = [float(d['avg_vehicles']) for d in data]
        
        plt.figure(figsize=(12, 6))
        bars = plt.bar(locations, counts, color='steelblue', edgecolor='navy')
        
        for bar in bars:
            height = bar.get_height()
            plt.text(bar.get_x() + bar.get_width()/2., height,
                    f'{int(height)}',
                    ha='center', va='bottom', fontweight='bold')
        
        plt.xlabel('Intersection', fontsize=12, fontweight='bold')
        plt.ylabel('Average Vehicle Count', fontsize=12, fontweight='bold')
        plt.title(f'Average Traffic Volume by Location (Last {hours} hours)', 
                 fontsize=14, fontweight='bold')
        plt.xticks(rotation=45, ha='right')
        plt.tight_layout()
        plt.grid(axis='y', alpha=0.3)
        plt.show()
    
    def plot_emergency_response_stats(self):
        """Visualize emergency vehicle statistics"""
        query = """
            SELECT vehicle_type, COUNT(*) as count
            FROM emergency_vehicles
            WHERE status = 'responding'
            GROUP BY vehicle_type
        """
        data = self.db.fetch_all(query)
        
        if not data:
            messagebox.showinfo("Info", "No active emergency vehicles")
            return
        
        vehicle_types = [d['vehicle_type'].replace('_', ' ').title() for d in data]
        counts = [int(d['count']) for d in data]
        
        plt.figure(figsize=(8, 8))
        colors = ['#ff6b6b', '#4ecdc4', '#45b7d1']
        plt.pie(counts, labels=vehicle_types, autopct='%1.1f%%', 
               colors=colors, startangle=90, 
               textprops={'fontsize': 12, 'fontweight': 'bold'})
        plt.title('Active Emergency Vehicles by Type', 
                 fontsize=14, fontweight='bold')
        plt.tight_layout()
        plt.show()


# ==================== GUI APPLICATION ====================
class TrafficManagementGUI:
    def __init__(self, root, db_manager, signal_controller, accident_detector, visualizer):
        self.root = root
        self.db = db_manager
        self.signal_controller = signal_controller
        self.accident_detector = accident_detector
        self.visualizer = visualizer
        
        self.root.title("Smart Traffic Management System")
        self.root.geometry("1200x800")
        self.root.configure(bg='#2c3e50')
        
        self.monitoring = False
        self.setup_gui()
        
    def setup_gui(self):
        """Setup GUI components"""
        # Configure ttk style
        style = ttk.Style()
        style.theme_use('clam')
        style.configure('Treeview', 
                       background='#34495e',
                       foreground='white',
                       fieldbackground='#34495e',
                       rowheight=25)
        style.map('Treeview', background=[('selected', '#3498db')])
        
        # Title
        title_frame = tk.Frame(self.root, bg='#34495e', height=80)
        title_frame.pack(fill='x')
        
        title_label = tk.Label(title_frame, 
                              text="🚦 Smart Traffic Management System", 
                              font=('Helvetica', 24, 'bold'), 
                              bg='#34495e', fg='white')
        title_label.pack(pady=20)
        
        # Main container
        main_frame = tk.Frame(self.root, bg='#2c3e50')
        main_frame.pack(fill='both', expand=True, padx=20, pady=20)
        
        # Left panel
        left_frame = tk.Frame(main_frame, bg='#34495e', width=400)
        left_frame.pack(side='left', fill='both', padx=(0, 10))
        
        control_label = tk.Label(left_frame, text="Control Panel", 
                                font=('Helvetica', 16, 'bold'),
                                bg='#34495e', fg='white')
        control_label.pack(pady=20)
        
        self.start_btn = tk.Button(left_frame, text="▶ Start Monitoring", 
                                   command=self.start_monitoring,
                                   font=('Helvetica', 12, 'bold'),
                                   bg='#27ae60', fg='white',
                                   width=20, height=2,
                                   cursor='hand2')
        self.start_btn.pack(pady=10)
        
        self.stop_btn = tk.Button(left_frame, text="⏸ Stop Monitoring", 
                                  command=self.stop_monitoring,
                                  font=('Helvetica', 12, 'bold'),
                                  bg='#e74c3c', fg='white',
                                  width=20, height=2,
                                  state='disabled',
                                  cursor='hand2')
        self.stop_btn.pack(pady=10)
        
        tk.Button(left_frame, text="📊 View Traffic Stats", 
                 command=self.show_traffic_stats,
                 font=('Helvetica', 12),
                 bg='#3498db', fg='white',
                 width=20, height=2,
                 cursor='hand2').pack(pady=10)
        
        tk.Button(left_frame, text="🚨 Check Accidents", 
                 command=self.check_accidents,
                 font=('Helvetica', 12),
                 bg='#e67e22', fg='white',
                 width=20, height=2,
                 cursor='hand2').pack(pady=10)
        
        tk.Button(left_frame, text="📈 Generate Reports", 
                 command=self.generate_reports,
                 font=('Helvetica', 12),
                 bg='#9b59b6', fg='white',
                 width=20, height=2,
                 cursor='hand2').pack(pady=10)
        
        # Status display
        status_label = tk.Label(left_frame, text="System Status", 
                               font=('Helvetica', 14, 'bold'),
                               bg='#34495e', fg='white')
        status_label.pack(pady=(30, 10))
        
        self.status_text = tk.Text(left_frame, height=10, width=35,
                                   font=('Courier', 10),
                                   bg='#1a1a1a', fg='#00ff00',
                                   wrap='word')
        self.status_text.pack(pady=10, padx=10)
        
        # Right panel
        right_frame = tk.Frame(main_frame, bg='#34495e')
        right_frame.pack(side='right', fill='both', expand=True)
        
        data_label = tk.Label(right_frame, text="Live Intersection Data", 
                             font=('Helvetica', 16, 'bold'),
                             bg='#34495e', fg='white')
        data_label.pack(pady=20)
        
        # Treeview
        tree_frame = tk.Frame(right_frame, bg='#34495e')
        tree_frame.pack(fill='both', expand=True, padx=10, pady=10)
        
        columns = ('ID', 'Name', 'Status', 'Vehicle Count', 'Last Updated')
        self.tree = ttk.Treeview(tree_frame, columns=columns, 
                                show='headings', height=15)
        
        for col in columns:
            self.tree.heading(col, text=col)
            self.tree.column(col, width=120, anchor='center')
        
        # Scrollbar
        scrollbar = ttk.Scrollbar(tree_frame, orient='vertical', 
                                 command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        
        self.tree.pack(side='left', fill='both', expand=True)
        scrollbar.pack(side='right', fill='y')
        
        self.log_status("System initialized. Ready to start.")
    
    def log_status(self, message):
        """Log message to status text widget"""
        timestamp = datetime.datetime.now().strftime('%H:%M:%S')
        self.status_text.insert('end', f"[{timestamp}] {message}\n")
        self.status_text.see('end')
    
    def start_monitoring(self):
        """Start traffic monitoring"""
        self.monitoring = True
        self.start_btn.config(state='disabled')
        self.stop_btn.config(state='normal')
        self.log_status("Monitoring started...")
        self.monitor_loop()
    
    def stop_monitoring(self):
        """Stop traffic monitoring"""
        self.monitoring = False
        self.start_btn.config(state='normal')
        self.stop_btn.config(state='disabled')
        self.log_status("Monitoring stopped.")
    
    def monitor_loop(self):
        """Monitor loop using root.after instead of threading"""
        if self.monitoring:
            self.update_intersection_data()
            self.root.after(5000, self.monitor_loop)  # Update every 5 seconds
    
    def update_intersection_data(self):
        """Update intersection data in treeview"""
        query = """
            SELECT i.intersection_id, i.name, i.current_status, 
                   t.vehicle_count, i.last_updated
            FROM intersections i
            LEFT JOIN (
                SELECT intersection_id, vehicle_count, timestamp
                FROM traffic_data td1
                WHERE timestamp = (
                    SELECT MAX(timestamp) 
                    FROM traffic_data td2 
                    WHERE td2.intersection_id = td1.intersection_id
                )
            ) t ON i.intersection_id = t.intersection_id
        """
        data = self.db.fetch_all(query)
        
        # Clear existing
        for item in self.tree.get_children():
            self.tree.delete(item)
        
        # Insert new data
        for row in data:
            vehicle_count = row['vehicle_count'] if row['vehicle_count'] else 'N/A'
            last_update = row['last_updated'].strftime('%H:%M:%S') if row['last_updated'] else 'N/A'
            
            self.tree.insert('', 'end', values=(
                row['intersection_id'],
                row['name'],
                row['current_status'].upper() if row['current_status'] else 'UNKNOWN',
                vehicle_count,
                last_update
            ))
    
    def show_traffic_stats(self):
        """Display traffic statistics"""
        self.log_status("Generating traffic statistics...")
        try:
            self.visualizer.plot_vehicle_count_by_location()
        except Exception as e:
            messagebox.showerror("Error", f"Failed to generate stats: {str(e)}")
    
    def check_accidents(self):
        """Check for active accidents"""
        query = """
            SELECT a.*, i.name as intersection_name
            FROM accidents a
            JOIN intersections i ON a.intersection_id = i.intersection_id
            WHERE a.status != 'resolved'
            ORDER BY a.timestamp DESC
        """
        accidents = self.db.fetch_all(query)
        
        if not accidents:
            messagebox.showinfo("Accidents", "No active accidents reported.")
            self.log_status("No active accidents.")
        else:
            msg = f"Active Accidents: {len(accidents)}\n\n"
            for acc in accidents[:5]:
                msg += f"• {acc['intersection_name']}\n"
                msg += f"  Severity: {acc['severity'].upper()}\n"
                msg += f"  Time: {acc['timestamp'].strftime('%Y-%m-%d %H:%M')}\n\n"
            messagebox.showwarning("Active Accidents", msg)
            self.log_status(f"Found {len(accidents)} active accidents.")
    
    def generate_reports(self):
        """Generate comprehensive reports"""
        self.log_status("Generating comprehensive reports...")
        try:
            self.visualizer.plot_vehicle_count_by_location(hours=24)
            self.visualizer.plot_emergency_response_stats()
        except Exception as e:
            messagebox.showerror("Error", f"Failed to generate reports: {str(e)}")


# ==================== MAIN APPLICATION ====================
def main():
    """Main application entry point"""
    print("=" * 60)
    print("Smart Traffic Management System")
    print("=" * 60)
    
    # Initialize database
    db = DatabaseManager()
    if not db.connect():
        messagebox.showerror("Database Error", 
                           "Failed to connect to database. Please check your configuration.")
        return
    
    # Initialize controllers
    signal_controller = TrafficSignalController(db)
    accident_detector = AccidentDetectionSystem(db)
    visualizer = TrafficVisualizer(db)
    
    # Launch GUI
    root = tk.Tk()
    app = TrafficManagementGUI(root, db, signal_controller, 
                              accident_detector, visualizer)
    
    # Handle window close
    def on_closing():
        if app.monitoring:
            if messagebox.askokcancel("Quit", 
                "Monitoring is active. Do you want to quit?"):
                app.stop_monitoring()
                db.close()
                root.destroy()
        else:
            db.close()
            root.destroy()
    
    root.protocol("WM_DELETE_WINDOW", on_closing)
    root.mainloop()


if __name__ == "__main__":
    main()
