#!/usr/bin/env python3

import os

import yaml
from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import (DeclareLaunchArgument, EmitEvent, ExecuteProcess, GroupAction,
                            OpaqueFunction, RegisterEventHandler, TimerAction)
from launch.conditions import IfCondition
from launch.event_handlers import OnProcessExit, OnProcessIO
from launch.events import matches_action
from launch.events.process import ShutdownProcess
from launch.logging import get_logger
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import ComposableNodeContainer, LoadComposableNodes, PushRosNamespace
from launch_ros.descriptions import ComposableNode

# Messages that v4l2_camera logs when it gives up starting the stream
# (V4l2CameraDevice::start() and initMemoryMapping() of tier4/ros2_v4l2_camera).
# Check them when the version of ros2_v4l2_camera in drs.repos is changed.
STREAM_START_FAILURES = (
    b'Failed stream start',
    b'Buffer failure on capture start',
    b'Insufficient buffer memory',
    b'Failed mapping device memory',
)


def read_ros_parameter(param_file, name):
    """Read a parameter from a ROS 2 parameter file with a '/**' section."""
    with open(param_file) as f:
        data = yaml.safe_load(f)
    return data['/**']['ros__parameters'][name]


class CameraContainer:
    """Run the container of one camera, and restart it when the stream fails to start.

    Starting the stream can fail transiently (e.g. the camera ISP rejects the mode command and
    STREAMON returns EBUSY). v4l2_camera then stays loaded without publishing anything. It never
    closes the video device, so loading the node again in the same process is not enough: the
    whole container is restarted. Each camera has its own container, so the containers of the
    other cameras keep running.

    This works only when the camera driver reports the failure. With tier4-camera-gmsl v2.x
    STREAMON succeeds even if the camera does not start, and nothing is retried.
    """

    def __init__(self, name, namespace, composable_nodes, retry_max, retry_interval):
        self._name = name
        self._namespace = namespace
        self._composable_nodes = composable_nodes
        self._retry_max = retry_max
        self._retry_interval = retry_interval
        self._retries = 0
        self._logger = get_logger(name)

    def create(self):
        """Return the actions that start the container, and those that load the nodes into it."""
        # An action can be executed only once, so every attempt needs new ones.
        # The namespace is absolute because retries run outside the group of the camera.
        # The name differs for every retry: if the previous container was killed, its load_node
        # service is still advertised for a while, and requests to the same name would get lost.
        name = f'{self._name}_retry{self._retries}' if self._retries else self._name
        container = ComposableNodeContainer(
            name=name,
            namespace=self._namespace,
            package='rclcpp_components',
            executable='component_container',
            output='screen'
        )
        attempt = {'failed': False, 'retry': False, 'tail': b''}

        def on_output(event):
            if attempt['failed']:
                return None
            # A message can be split into two events
            text = attempt['tail'] + event.text
            attempt['tail'] = text[-100:]
            if not any(message in text for message in STREAM_START_FAILURES):
                return None
            attempt['failed'] = True
            if 0 <= self._retry_max <= self._retries:
                self._logger.error(
                    f'Failed to start the stream after {self._retries} retries; giving up')
                return None
            self._retries += 1
            self._logger.warning(
                f'Failed to start the stream; restarting the container in '
                f'{self._retry_interval} s (retry {self._retries})')
            attempt['retry'] = True
            # Waiting before the shutdown also lets the node loading finish
            return [TimerAction(
                period=self._retry_interval,
                actions=[EmitEvent(event=ShutdownProcess(
                    process_matcher=matches_action(container)))]
            )]

        def on_exit(_event, context):
            if context.is_shutdown or not attempt['retry']:
                return None
            start, load = self.create()
            return start + load

        start = [
            RegisterEventHandler(OnProcessIO(
                target_action=container, on_stdout=on_output, on_stderr=on_output)),
            RegisterEventHandler(OnProcessExit(target_action=container, on_exit=on_exit)),
            container,
        ]
        load = [
            LoadComposableNodes(
                composable_node_descriptions=[node], target_container=container)
            for node in self._composable_nodes
        ]
        return start, load


def launch_setup(context, *args, **kwargs):
    """Generate camera launch components with proper delay."""
    # Get launch configurations from context
    camera_id = LaunchConfiguration('camera_id').perform(context)
    param_root_dir = LaunchConfiguration('param_root_dir').perform(context)
    live_sensor = LaunchConfiguration('live_sensor').perform(context)
    set_readout_delay = LaunchConfiguration('set_readout_delay').perform(context)
    startup_delay = float(LaunchConfiguration('startup_delay').perform(context))
    use_v4l2_buffer_timestamps = LaunchConfiguration('use_v4l2_buffer_timestamps').perform(context)
    start_retry_max = int(LaunchConfiguration('start_retry_max').perform(context))
    start_retry_interval = float(LaunchConfiguration('start_retry_interval').perform(context))

    # Without live sensors (e.g. replaying a rosbag) no camera driver is started
    if live_sensor.lower() != 'true':
        return []

    # Create the root container name
    root_container_name = f'camera{camera_id}_container'
    camera_namespace = f'/sensing/camera/camera{camera_id}'

    # Load v4l2_camera composable node
    v4l2_camera_node = ComposableNode(
        package='v4l2_camera',
        plugin='v4l2_camera::V4L2Camera',
        name='v4l2_camera',
        namespace=camera_namespace,
        remappings=[
            ('image_raw', 'image_raw'),
            ('image_raw/compressed', 'image_raw/compressed'),
            ('image_raw/compressedDepth', 'image_raw/compressedDepth'),
            ('image_raw/theora', 'image_raw/theora')
        ],
        parameters=[
            f'{param_root_dir}/camera{camera_id}/v4l2_camera.param.yaml',
            {
                'camera_frame_id': f'camera{camera_id}/camera_optical_link',
                'camera_info_url': f'file://{param_root_dir}/camera{camera_id}/camera_info.yaml',
                'use_sensor_data_qos': False,
                'publish_rate': -1.0,
                'use_image_transport': False,
                'use_v4l2_buffer_timestamps': use_v4l2_buffer_timestamps.lower() == 'true'
            }
        ],
        extra_arguments=[{'use_intra_process_comms': True}]
    )

    # Load accelerated_image_processor composable node
    accelerated_image_processor_node = ComposableNode(
        package='accelerated_image_processor',
        plugin='gpu_imgproc::GpuImgProc',
        name='accelerated_img_proc',
        namespace=camera_namespace,
        remappings=[
            ('image_raw', 'image_raw'),
            ('camera_info', 'camera_info'),
            ('image_raw/compressed', 'image_raw/compressed')
        ],
        parameters=[
            f'{param_root_dir}/camera{camera_id}/accelerated_image_processor.param.yaml'
        ],
        extra_arguments=[{'use_intra_process_comms': True}]
    )

    # Run both nodes in one container, which is restarted when the stream fails to start
    start_container, load_nodes = CameraContainer(
        name=root_container_name,
        namespace=camera_namespace,
        composable_nodes=[v4l2_camera_node, accelerated_image_processor_node],
        retry_max=start_retry_max,
        retry_interval=start_retry_interval,
    ).create()

    # Set the camera controls (trigger mode, readout delay, ...) before the stream starts.
    # tier4-camera-gmsl v3.x takes them as V4L2 controls and applies them at STREAMON,
    # so the camera nodes are loaded only after this has finished.
    v4l2_param_file = f'{param_root_dir}/camera{camera_id}/v4l2_camera.param.yaml'
    set_controls_cmd = [
        'python3',
        os.path.join(get_package_share_directory('drs_launch'), 'scripts', 'set_camera_controls.py'),
        '--video-device', read_ros_parameter(v4l2_param_file, 'video_device'),
    ]
    if set_readout_delay.lower() == 'true':
        delay_ms = read_ros_parameter(
            f'{param_root_dir}/camera{camera_id}/readout_delay.param.yaml', 'delay_ms')
        set_controls_cmd += ['--readout-delay-us', str(int(delay_ms) * 1000)]
    set_camera_controls = ExecuteProcess(
        cmd=set_controls_cmd,
        name=f'set_camera_controls_{camera_id}',
        output='screen',
        condition=IfCondition(LaunchConfiguration('live_sensor'))
    )
    load_camera_nodes = RegisterEventHandler(
        OnProcessExit(
            target_action=set_camera_controls,
            on_exit=load_nodes
        )
    )

    # Group all actions with explicit namespace
    camera_group = GroupAction([
        PushRosNamespace(camera_namespace),
        *start_container,
        set_camera_controls,
        load_camera_nodes
    ])

    # If delay is specified, wrap in TimerAction
    if startup_delay > 0:
        return [TimerAction(
            period=startup_delay,
            actions=[camera_group]
        )]
    else:
        return [camera_group]


def generate_launch_description():
    # Declare launch arguments
    camera_id_arg = DeclareLaunchArgument(
        'camera_id',
        description='Camera ID number'
    )

    param_root_dir_arg = DeclareLaunchArgument(
        'param_root_dir',
        description='Root directory for parameter files'
    )

    live_sensor_arg = DeclareLaunchArgument(
        'live_sensor',
        description='Whether to boot sensor drivers for online mode'
    )

    set_readout_delay_arg = DeclareLaunchArgument(
        'set_readout_delay',
        default_value='true',
        description='Whether to set the readout delay in readout_delay.param.yaml (C2 cameras)'
    )

    startup_delay_arg = DeclareLaunchArgument(
        'startup_delay',
        default_value='0.0',
        description='Delay in seconds before starting the camera'
    )

    use_v4l2_buffer_timestamps_arg = DeclareLaunchArgument(
        'use_v4l2_buffer_timestamps',
        default_value='true',
        description='Use v4l2 buffer timestamps instead of ROS system time'
    )

    start_retry_max_arg = DeclareLaunchArgument(
        'start_retry_max',
        default_value='10',
        description='Number of retries when the stream fails to start (negative: retry forever)'
    )

    start_retry_interval_arg = DeclareLaunchArgument(
        'start_retry_interval',
        default_value='2.0',
        description='Delay in seconds before the camera container is restarted for a retry'
    )

    # Return the launch description
    return LaunchDescription([
        camera_id_arg,
        param_root_dir_arg,
        live_sensor_arg,
        set_readout_delay_arg,
        startup_delay_arg,
        use_v4l2_buffer_timestamps_arg,
        start_retry_max_arg,
        start_retry_interval_arg,
        OpaqueFunction(function=launch_setup)
    ])
